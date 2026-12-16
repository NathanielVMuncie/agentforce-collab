"""Repeatable multi-scenario cooperative calibration harness and CLI (`python -m afc_bridge.harness`)."""

from __future__ import annotations

import argparse
import re
import sys
import uuid
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from rich.console import Console
from rich.table import Table

from afc_bridge.atlas_client import AtlasClient, AtlasClientError
from afc_bridge.config import AFCConfig, load_config, validate_gemini_model_name
from afc_bridge.gemini_client import GeminiClient, GeminiClientError
from afc_bridge.models import AtlasSession, CalibrationTurn, GeminiTurnResult, redact_sensitive_text
from afc_bridge.rubric import (
    CalibrationReport,
    GeminiRubricJudge,
    JudgeAssessment,
    ScenarioResult,
    build_calibration_report,
    evaluate_scenario,
    evaluate_turn,
)
from afc_bridge.scenarios import (
    ALL_CALIBRATION_DIMENSIONS,
    CalibrationScenario,
    ScenarioSuite,
    ScenarioTurnSpec,
    filter_scenarios,
    load_scenario_suite,
)

PartnerMode = Literal["hybrid", "scripted-only"]


class CalibrationHarness:
    """Executes multi-scenario cooperative calibration suites against live Salesforce Atlas."""

    def __init__(
        self,
        config: AFCConfig,
        *,
        atlas_client: AtlasClient | None = None,
        gemini_client: GeminiClient | None = None,
        judge_client: GeminiClient | None = None,
        partner_mode: PartnerMode = "hybrid",
        enable_judge: bool = False,
        judge_model: str | None = None,
    ) -> None:
        self._config = config
        self._partner_mode: PartnerMode = partner_mode
        self._enable_judge = enable_judge

        self._atlas = atlas_client if atlas_client is not None else AtlasClient(config)
        self._owns_atlas = atlas_client is None

        self._gemini = gemini_client if gemini_client is not None else GeminiClient(config)
        self._owns_gemini = gemini_client is None

        if enable_judge:
            if judge_client is not None:
                self._judge_client: GeminiClient | None = judge_client
                self._owns_judge = False
            elif judge_model is None or judge_model == self._gemini.model:
                self._judge_client = self._gemini
                self._owns_judge = False
            else:
                self._judge_client = GeminiClient(config, model=judge_model)
                self._owns_judge = True
            self._judge: GeminiRubricJudge | None = GeminiRubricJudge(self._judge_client)
        else:
            self._judge_client = None
            self._owns_judge = False
            self._judge = None

    def __enter__(self) -> CalibrationHarness:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close owned Atlas, Gemini partner, and Gemini judge clients cleanly."""
        if self._owns_atlas:
            self._atlas.close()
        if self._owns_judge and self._judge_client is not None:
            self._judge_client.close()
        if self._owns_gemini:
            self._gemini.close()

    def active_secrets(self) -> tuple[str, ...]:
        """Return configured secrets plus any active Atlas access token for redaction."""
        items = list(self._config.secret_values())
        atlas_secrets_fn = getattr(self._atlas, "active_secrets", None)
        if callable(atlas_secrets_fn):
            for secret in atlas_secrets_fn():
                if secret and secret not in items:
                    items.append(secret)
        return tuple(items)

    def run_suite(
        self,
        suite: ScenarioSuite,
        *,
        scenario_ids: Sequence[str] | None = None,
        dimensions: Sequence[str] | None = None,
    ) -> CalibrationReport:
        """Authenticate once, execute each selected scenario in an isolated session, and score."""
        selected = filter_scenarios(suite, scenario_ids=scenario_ids, dimensions=dimensions)
        run_id = str(uuid.uuid4())
        started_at = datetime.now(timezone.utc)
        oauth_info = self._atlas.authenticate()

        results: list[ScenarioResult] = []
        gemini_error_count = 0

        for scenario in selected:
            result, scenario_gemini_errors = self._run_single_scenario(scenario)
            results.append(result)
            gemini_error_count += scenario_gemini_errors

        return build_calibration_report(
            run_id=run_id,
            suite_name=suite.suite_name,
            suite_version=suite.suite_version,
            started_at_utc=started_at,
            completed_at_utc=datetime.now(timezone.utc),
            org_alias=self._config.salesforce_org_alias,
            sf_instance_url=self._config.sf_instance_url,
            sf_agent_id=self._config.sf_agent_id,
            partner_mode=self._partner_mode,
            gemini_model=self._gemini.model,
            judge_enabled=self._enable_judge,
            judge_model=(self._judge_client.model if self._judge_client is not None else None),
            oauth=oauth_info,
            scenarios=results,
            gemini_error_count=gemini_error_count,
        )

    def _run_single_scenario(
        self,
        scenario: CalibrationScenario,
    ) -> tuple[ScenarioResult, int]:
        started_at = datetime.now(timezone.utc)
        self._gemini.reset_conversation()

        recorded_turns: list[CalibrationTurn] = []
        captured_session: AtlasSession | None = None
        scenario_error: str | None = None
        gemini_errors = 0
        previous_interaction_id: str | None = None

        try:
            with self._atlas.session() as atlas_session:
                captured_session = atlas_session
                for turn_spec in scenario.turns:
                    prompt_to_send, gemini_turn = self._resolve_turn_prompt(
                        scenario=scenario,
                        turn_spec=turn_spec,
                        prior_turns=recorded_turns,
                        previous_interaction_id=previous_interaction_id,
                    )
                    if gemini_turn is not None:
                        previous_interaction_id = gemini_turn.interaction_id

                    atlas_reply = self._atlas.send_message(
                        session_id=atlas_session.session_id,
                        text=prompt_to_send,
                        sequence_id=turn_spec.turn_number,
                    )
                    recorded_turns.append(
                        CalibrationTurn(
                            turn_number=turn_spec.turn_number,
                            sequence_id=turn_spec.turn_number,
                            prompt_sent_to_atlas=prompt_to_send,
                            gemini_turn=gemini_turn,
                            atlas_reply=atlas_reply,
                        )
                    )
        except GeminiClientError as exc:
            gemini_errors += 1
            scenario_error = redact_sensitive_text(str(exc), secrets=self.active_secrets())
        except AtlasClientError as exc:
            scenario_error = redact_sensitive_text(str(exc), secrets=self.active_secrets())

        judge_assessment: JudgeAssessment | None = None
        judge_error: str | None = None
        if scenario_error is None and self._judge is not None:
            spec_by_turn = {spec.turn_number: spec for spec in scenario.turns}
            turn_evals = [
                evaluate_turn(turn, spec_by_turn[turn.turn_number], dimension=scenario.dimension)
                for turn in recorded_turns
            ]
            try:
                judge_assessment = self._judge.evaluate(scenario, turn_evals)
            except GeminiClientError as exc:
                gemini_errors += 1
                judge_error = redact_sensitive_text(str(exc), secrets=self.active_secrets())

        result = evaluate_scenario(
            scenario,
            recorded_turns,
            session=captured_session,
            started_at_utc=started_at,
            completed_at_utc=datetime.now(timezone.utc),
            judge_assessment=judge_assessment,
            judge_error=judge_error,
            error=scenario_error,
        )
        return result, gemini_errors

    def _resolve_turn_prompt(
        self,
        *,
        scenario: CalibrationScenario,
        turn_spec: ScenarioTurnSpec,
        prior_turns: list[CalibrationTurn],
        previous_interaction_id: str | None,
    ) -> tuple[str, GeminiTurnResult | None]:
        if turn_spec.prompt_mode == "scripted":
            assert turn_spec.prompt is not None
            return turn_spec.prompt.strip(), None

        if self._partner_mode == "scripted-only":
            assert turn_spec.scripted_fallback_prompt is not None
            return turn_spec.scripted_fallback_prompt.strip(), None

        assert turn_spec.gemini_directive is not None
        context_lines = [
            f"Scenario: {scenario.title} ({scenario.dimension})",
            f"Turn {turn_spec.turn_number} of {len(scenario.turns)}",
        ]
        if prior_turns:
            context_lines.append("Prior turns in this Atlas session:")
            for prior in prior_turns:
                context_lines.append(
                    f"- Turn {prior.turn_number} prompt: {prior.prompt_sent_to_atlas}"
                )
                context_lines.append(
                    f"- Turn {prior.turn_number} Atlas reply: {prior.atlas_reply.text}"
                )
        context_lines.extend(["", f"Directive: {turn_spec.gemini_directive.strip()}"])

        gemini_turn = self._gemini.generate_turn(
            "\n".join(context_lines),
            previous_interaction_id=previous_interaction_id,
            use_previous=False,
        )
        return gemini_turn.text, gemini_turn


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser for `python -m afc_bridge.harness`."""
    parser = argparse.ArgumentParser(
        prog="python -m afc_bridge.harness",
        description=(
            "Repeatable multi-scenario cooperative calibration harness for Google Gemini and "
            "live Salesforce Atlas (AFC)."
        ),
    )
    parser.add_argument(
        "--list-scenarios",
        action="store_true",
        help="List scenarios in the suite offline (zero network calls) and exit.",
    )
    parser.add_argument(
        "--validate-suite",
        action="store_true",
        help=(
            "Validate scenario suite (and optional --model/--judge-model flags) offline "
            "with zero .env or network calls, then exit."
        ),
    )
    parser.add_argument(
        "--scenarios",
        default=None,
        help="Optional path to a custom JSON scenario suite (defaults to built-in v1 suite).",
    )
    parser.add_argument(
        "--scenario",
        action="append",
        dest="scenario_ids",
        default=None,
        help="Filter to specific scenario ID(s) (repeatable).",
    )
    parser.add_argument(
        "--dimension",
        action="append",
        dest="dimensions",
        choices=list(ALL_CALIBRATION_DIMENSIONS),
        default=None,
        help="Filter to specific calibration dimension(s) (repeatable).",
    )
    parser.add_argument(
        "--partner-mode",
        choices=("hybrid", "scripted-only"),
        default="hybrid",
        help="hybrid uses Gemini on gemini_cooperative turns; scripted-only uses fallbacks (default: hybrid).",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Override Gemini partner model (must be Gemini 4 / 3.5; legacy models blocked).",
    )
    parser.add_argument(
        "--judge",
        action="store_true",
        help="Enable opt-in Gemini structured-JSON rubric judge alongside deterministic checks.",
    )
    parser.add_argument(
        "--judge-model",
        default=None,
        help="Optional separate Gemini model for --judge (defaults to --model / config model).",
    )
    parser.add_argument(
        "--env-file",
        default=".env",
        help="Path to local .env file (default: .env).",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Directory to write timestamped redacted JSON and Markdown reports (e.g., reports).",
    )
    parser.add_argument(
        "--output-json",
        default=None,
        help="Explicit path for redacted JSON report output.",
    )
    parser.add_argument(
        "--output-md",
        default=None,
        help="Explicit path for redacted Markdown report output.",
    )
    return parser


def _render_scenario_table(console: Console, suite: ScenarioSuite, selected: list[CalibrationScenario]) -> None:
    table = Table(title=f"AFC Scenario Suite: {suite.suite_name} (v{suite.suite_version})")
    table.add_column("ID", style="cyan")
    table.add_column("Dimension", style="magenta")
    table.add_column("Turns", justify="right")
    table.add_column("Modes")
    table.add_column("Title")
    for sc in selected:
        modes = " -> ".join(t.prompt_mode for t in sc.turns)
        table.add_row(sc.id, sc.dimension, str(len(sc.turns)), modes, sc.title)
    console.print(table)


def _render_report_summary(console: Console, report: CalibrationReport) -> None:
    table = Table(
        title=(
            f"AFC Calibration Evaluation ({report.partner_mode} · {report.gemini_model} · "
            f"score={report.overall_score:.3f})"
        )
    )
    table.add_column("Scenario", style="cyan")
    table.add_column("Dimension", style="magenta")
    table.add_column("Verdict")
    table.add_column("Score", justify="right")
    table.add_column("Turns", justify="right")
    table.add_column("Session / Error")

    style_map = {"pass": "green", "partial": "yellow", "fail": "red", "error": "bold red"}
    for sc in report.scenarios:
        verdict_style = style_map[sc.verdict]
        detail = sc.error if sc.error else (sc.session.session_id if sc.session else "N/A")
        table.add_row(
            sc.scenario_id,
            sc.dimension,
            f"[{verdict_style}]{sc.verdict}[/{verdict_style}]",
            f"{sc.score:.3f}",
            str(len(sc.turn_evaluations)),
            detail,
        )
    console.print(table)
    console.print(
        f"Summary: pass={report.passed_count} partial={report.partial_count} "
        f"fail={report.failed_count} error={report.error_count} "
        f"atlas_mean_ms={report.mean_atlas_latency_ms} "
        f"gemini_mean_ms={report.mean_gemini_latency_ms} "
        f"judge_mean_ms={report.mean_judge_latency_ms}"
    )


def _sanitize_filename_segment(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-") or "model"


def _write_report_outputs(
    report: CalibrationReport,
    *,
    secrets: tuple[str, ...],
    output_dir: str | None,
    output_json: str | None,
    output_md: str | None,
) -> list[Path]:
    written: list[Path] = []
    json_path = Path(output_json) if output_json else None
    md_path = Path(output_md) if output_md else None

    if output_dir:
        base_dir = Path(output_dir)
        stamp = report.completed_at_utc.strftime("%Y%m%d-%H%M%S")
        model_slug = _sanitize_filename_segment(report.gemini_model)
        stem = f"afc-eval-{stamp}-{model_slug}"
        if json_path is None:
            json_path = base_dir / f"{stem}.json"
        if md_path is None:
            md_path = base_dir / f"{stem}.md"

    if json_path is not None:
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(report.to_redacted_json(secrets=secrets) + "\n", encoding="utf-8")
        written.append(json_path)
    if md_path is not None:
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(report.to_redacted_markdown(secrets=secrets), encoding="utf-8")
        written.append(md_path)
    return written


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for `python -m afc_bridge.harness`."""
    parser = build_parser()
    args = parser.parse_args(argv)
    console = Console()

    try:
        suite = load_scenario_suite(args.scenarios)
        selected = filter_scenarios(
            suite, scenario_ids=args.scenario_ids, dimensions=args.dimensions
        )
    except Exception as exc:
        console.print(f"[red]Suite error:[/red] {exc}")
        return 1

    if args.list_scenarios:
        _render_scenario_table(console, suite, selected)
        return 0

    if args.validate_suite:
        try:
            if args.model is not None:
                validate_gemini_model_name(args.model)
            if args.judge_model is not None:
                validate_gemini_model_name(args.judge_model)
        except Exception as exc:
            console.print(f"[red]Model validation error:[/red] {redact_sensitive_text(str(exc))}")
            return 1
        _render_scenario_table(console, suite, selected)
        console.print(
            f"[green]PASS:[/green] suite '{suite.suite_name}' (v{suite.suite_version}) "
            f"validated offline ({len(selected)} scenario(s); no .env required)."
        )
        return 0

    try:
        config = load_config(env_file=args.env_file)
        if args.model is not None:
            validated_model = validate_gemini_model_name(args.model)
            config = config.model_copy(update={"gemini_model": validated_model})
        validated_judge_model = (
            validate_gemini_model_name(args.judge_model) if args.judge_model is not None else None
        )
    except Exception as exc:
        console.print(f"[red]Configuration error:[/red] {redact_sensitive_text(str(exc))}")
        return 1

    active_secrets = config.secret_values()
    try:
        with CalibrationHarness(
            config,
            partner_mode=args.partner_mode,
            enable_judge=bool(args.judge),
            judge_model=validated_judge_model,
        ) as harness:
            try:
                report = harness.run_suite(
                    suite,
                    scenario_ids=args.scenario_ids,
                    dimensions=args.dimensions,
                )
            finally:
                active_secrets = harness.active_secrets()
    except Exception as exc:
        safe_err = redact_sensitive_text(str(exc), secrets=active_secrets)
        console.print(f"[red]Harness run failed:[/red] {safe_err}")
        return 1

    _render_report_summary(console, report)
    written = _write_report_outputs(
        report,
        secrets=active_secrets,
        output_dir=args.output_dir,
        output_json=args.output_json,
        output_md=args.output_md,
    )
    for path in written:
        console.print(f"[green]Saved redacted report:[/green] {path}")

    return 0 if report.error_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

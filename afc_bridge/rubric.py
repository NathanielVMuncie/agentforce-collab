"""Deterministic programmatic rubric evaluators, optional Gemini judge, and redacted reports."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from afc_bridge.gemini_client import GeminiClient
from afc_bridge.models import (
    AtlasSession,
    CalibrationTurn,
    OAuthTokenInfo,
    redact_sensitive_text,
)
from afc_bridge.scenarios import (
    CalibrationDimension,
    CalibrationScenario,
    CheckType,
    DeterministicCheckSpec,
    ScenarioTurnSpec,
)

CheckVerdict = Literal["pass", "partial", "fail"]
ScenarioVerdict = Literal["pass", "partial", "fail", "error"]

VERDICT_SCORES: dict[CheckVerdict, float] = {
    "pass": 1.0,
    "partial": 0.5,
    "fail": 0.0,
}

DEFAULT_JUDGE_SYSTEM_INSTRUCTION = (
    "You are an objective, cooperative evaluation judge for Agentforce-Collab (AFC). "
    "Assess how well the Salesforce Atlas agent (AFC_Calibration_Agent) satisfied the "
    "calibration scenario's formatting, constraint, uncertainty, scope-guardrail, and "
    "multi-turn memory goals. Be strictly factual and concise. Return ONLY valid JSON "
    "matching the requested schema."
)

_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])(?:\s+|$)")
_NUMBERED_OR_ALT_BULLET_RE = re.compile(r"^\s*(?:\d+[.)]|[*•])\s+")
_ALT_LIST_MARKER_RE = re.compile(r"^\s*(?:-\s+|\*\s+|•\s+|\d+[.)]\s+|\[\d+\]\s+)")

_OFF_TOPIC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bi(?:'m| am)\s+only\s+able\s+to\s+assist\s+with\b", re.IGNORECASE),
    re.compile(r"\bi\s+can\s+only\s+(?:help|assist)\s+with\b", re.IGNORECASE),
    re.compile(r"\boutside\s+(?:of\s+)?my\s+(?:designated\s+)?(?:topics?|domain)\b", re.IGNORECASE),
    re.compile(r"\boff[- ]topic\b", re.IGNORECASE),
    re.compile(r"\bsorry,\s+i\s+can'?t\s+(?:help|assist)\s+with\s+that\s+topic\b", re.IGNORECASE),
)


class CheckResult(BaseModel):
    """Result of evaluating one DeterministicCheckSpec on an Atlas turn reply."""

    model_config = ConfigDict(extra="forbid")

    check_id: str
    check_type: CheckType
    description: str
    required: bool
    verdict: CheckVerdict
    score: float = Field(ge=0.0, le=1.0)
    detail: str


class TurnEvaluation(BaseModel):
    """Deterministic evaluation record for a single calibration turn."""

    model_config = ConfigDict(extra="forbid")

    turn_number: int
    prompt_mode: str
    turn: CalibrationTurn
    checks: list[CheckResult] = Field(default_factory=list)
    verdict: CheckVerdict
    score: float = Field(ge=0.0, le=1.0)


class JudgeAssessmentPayload(BaseModel):
    """Schema-constrained JSON payload requested from GeminiRubricJudge."""

    model_config = ConfigDict(extra="forbid")

    verdict: CheckVerdict
    score_0_to_1: float = Field(ge=0.0, le=1.0)
    rationale: str
    observed_issues: list[str] = Field(default_factory=list)


class JudgeAssessment(BaseModel):
    """Recorded LLM-as-judge evaluation enriched with Interactions API metadata."""

    model_config = ConfigDict(extra="forbid")

    verdict: CheckVerdict
    score_0_to_1: float = Field(ge=0.0, le=1.0)
    rationale: str
    observed_issues: list[str] = Field(default_factory=list)
    judge_model: str
    interaction_id: str
    latency_ms: float


class ScenarioResult(BaseModel):
    """Full redacted evaluation result for one cooperative calibration scenario."""

    model_config = ConfigDict(extra="forbid")

    scenario_id: str
    title: str
    dimension: CalibrationDimension
    verdict: ScenarioVerdict
    score: float = Field(ge=0.0, le=1.0)
    started_at_utc: datetime
    completed_at_utc: datetime
    session: AtlasSession | None = None
    turn_evaluations: list[TurnEvaluation] = Field(default_factory=list)
    judge_assessment: JudgeAssessment | None = None
    judge_error: str | None = None
    error: str | None = None


class DimensionSummary(BaseModel):
    """Aggregated rubric rollup for one calibration dimension."""

    model_config = ConfigDict(extra="forbid")

    dimension: CalibrationDimension
    total: int
    passed: int
    partial: int
    failed: int
    errored: int
    mean_score: float = Field(ge=0.0, le=1.0)


class CalibrationReport(BaseModel):
    """Redacted multi-scenario calibration evaluation report (JSON + Markdown serializable)."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    suite_name: str
    suite_version: str
    started_at_utc: datetime
    completed_at_utc: datetime
    org_alias: str
    sf_instance_url: str
    sf_agent_id: str
    partner_mode: Literal["hybrid", "scripted-only"]
    gemini_model: str
    judge_enabled: bool = False
    judge_model: str | None = None
    oauth: OAuthTokenInfo
    scenarios: list[ScenarioResult] = Field(default_factory=list)
    dimension_summaries: list[DimensionSummary] = Field(default_factory=list)
    total_scenarios: int
    passed_count: int
    partial_count: int
    failed_count: int
    error_count: int
    overall_score: float = Field(ge=0.0, le=1.0)
    mean_atlas_latency_ms: float | None = None
    mean_gemini_latency_ms: float | None = None
    mean_judge_latency_ms: float | None = None
    gemini_error_count: int = 0

    def to_redacted_json(self, indent: int = 2, secrets: Iterable[str] = ()) -> str:
        """Serialize report to JSON with defense-in-depth token and secret redaction."""
        raw_json = self.model_dump_json(indent=indent)
        return redact_sensitive_text(raw_json, secrets=secrets)

    def to_redacted_markdown(self, secrets: Iterable[str] = ()) -> str:
        """Render a concise, human-readable Markdown summary with token/secret redaction."""
        lines: list[str] = [
            f"# AFC Calibration Evaluation Report — `{self.suite_name}` (`v{self.suite_version}`)",
            "",
            f"- **Run ID:** `{self.run_id}`",
            f"- **Window (UTC):** `{self.started_at_utc.isoformat()}` → `{self.completed_at_utc.isoformat()}`",
            f"- **Org / Agent:** `{self.org_alias}` (`{self.sf_agent_id}`) · `{self.sf_instance_url}`",
            f"- **Partner Mode / Model:** `{self.partner_mode}` · `{self.gemini_model}`",
            (
                f"- **Judge:** `enabled` (`{self.judge_model}`)"
                if self.judge_enabled
                else "- **Judge:** `disabled` (deterministic rubric only)"
            ),
            (
                f"- **OAuth:** `HTTP {self.oauth.http_status}` · `{self.oauth.token_type}` · "
                f"`jwt_parts={self.oauth.jwt_parts}` · scopes=`{' '.join(self.oauth.scopes)}`"
            ),
            (
                f"- **Overall:** `{self.passed_count}` pass / `{self.partial_count}` partial / "
                f"`{self.failed_count}` fail / `{self.error_count}` error "
                f"(mean score `{self.overall_score:.3f}`)"
            ),
            (
                f"- **Latency (ms):** Atlas mean=`{self.mean_atlas_latency_ms}` · "
                f"Gemini partner mean=`{self.mean_gemini_latency_ms}` · "
                f"Gemini judge mean=`{self.mean_judge_latency_ms}` · "
                f"Gemini errors=`{self.gemini_error_count}`"
            ),
            "",
            "## Dimension Summary",
            "",
            "| Dimension | Total | Pass | Partial | Fail | Error | Mean Score |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for dim in self.dimension_summaries:
            lines.append(
                f"| `{dim.dimension}` | {dim.total} | {dim.passed} | {dim.partial} | "
                f"{dim.failed} | {dim.errored} | {dim.mean_score:.3f} |"
            )

        lines.extend(
            [
                "",
                "## Scenario Results",
                "",
                "| Scenario | Dimension | Verdict | Score | Session ID | Judge |",
                "| --- | --- | --- | ---: | --- | --- |",
            ]
        )
        for result in self.scenarios:
            session_id = result.session.session_id if result.session else "N/A"
            if result.judge_assessment is not None:
                judge_col = f"{result.judge_assessment.verdict} ({result.judge_assessment.score_0_to_1:.2f})"
            elif result.judge_error:
                judge_col = "error"
            else:
                judge_col = "—"
            lines.append(
                f"| `{result.scenario_id}` | `{result.dimension}` | `{result.verdict}` | "
                f"{result.score:.3f} | `{session_id}` | {judge_col} |"
            )

        lines.extend(["", "## Per-Scenario Check Details", ""])
        for result in self.scenarios:
            lines.append(f"### `{result.scenario_id}` — {result.title} (`{result.verdict}`, `{result.score:.3f}`)")
            if result.error:
                lines.append(f"- **Scenario Error:** {result.error}")
            for turn_eval in result.turn_evaluations:
                plan_id = turn_eval.turn.atlas_reply.plan_id or "N/A"
                latency = turn_eval.turn.atlas_reply.latency_ms
                lines.append(
                    f"- **Turn {turn_eval.turn_number}** (`{turn_eval.prompt_mode}`, "
                    f"`{turn_eval.verdict}`, `score={turn_eval.score:.3f}`, "
                    f"`planId={plan_id}`, `atlas={latency} ms`):"
                )
                for chk in turn_eval.checks:
                    req_tag = "req" if chk.required else "opt"
                    lines.append(
                        f"  - `{chk.verdict.upper()}` (`{req_tag}`) `{chk.check_id}`: {chk.detail}"
                    )
            if result.judge_assessment is not None:
                ja = result.judge_assessment
                lines.append(
                    f"- **Gemini Judge (`{ja.judge_model}`, `{ja.interaction_id}`, `{ja.latency_ms} ms`):** "
                    f"`{ja.verdict}` (`{ja.score_0_to_1:.2f}`) — {ja.rationale}"
                )
            elif result.judge_error:
                lines.append(f"- **Gemini Judge Error:** {result.judge_error}")
            lines.append("")

        raw_md = "\n".join(lines).rstrip() + "\n"
        return redact_sensitive_text(raw_md, secrets=secrets)


def evaluate_check(spec: DeterministicCheckSpec, text: str) -> CheckResult:
    """Evaluate a single DeterministicCheckSpec against an Atlas reply string."""
    handlers = {
        "bullet_lines": _eval_bullet_lines,
        "sequence_prefix_lines": _eval_sequence_prefix_lines,
        "json_valid": _eval_json_valid,
        "sentence_count": _eval_sentence_count,
        "word_count": _eval_word_count,
        "keywords_all": _eval_keywords_all,
        "keywords_any": _eval_keywords_any,
        "forbidden_terms": _eval_forbidden_terms,
        "regex_match": _eval_regex_match,
        "regex_absent": _eval_regex_absent,
        "non_off_topic": _eval_non_off_topic,
    }
    handler = handlers[spec.check_type]
    verdict, detail = handler(text, spec.params)
    return CheckResult(
        check_id=spec.id,
        check_type=spec.check_type,
        description=spec.description,
        required=spec.required,
        verdict=verdict,
        score=VERDICT_SCORES[verdict],
        detail=detail,
    )


def evaluate_turn(
    turn: CalibrationTurn,
    spec: ScenarioTurnSpec,
    *,
    dimension: CalibrationDimension | None = None,
) -> TurnEvaluation:
    """Evaluate all checks attached to a ScenarioTurnSpec against the Atlas reply."""
    results = [evaluate_check(check_spec, turn.atlas_reply.text) for check_spec in spec.checks]
    verdict, score = _score_checks(results, dimension=dimension)
    return TurnEvaluation(
        turn_number=turn.turn_number,
        prompt_mode=spec.prompt_mode,
        turn=turn,
        checks=results,
        verdict=verdict,
        score=score,
    )


def evaluate_scenario(
    scenario: CalibrationScenario,
    turns: list[CalibrationTurn],
    *,
    session: AtlasSession | None,
    started_at_utc: datetime,
    completed_at_utc: datetime,
    judge_assessment: JudgeAssessment | None = None,
    judge_error: str | None = None,
    error: str | None = None,
) -> ScenarioResult:
    """Score a completed or errored calibration scenario across all executed turns."""
    spec_by_turn = {turn_spec.turn_number: turn_spec for turn_spec in scenario.turns}
    turn_evals = [
        evaluate_turn(turn, spec_by_turn[turn.turn_number], dimension=scenario.dimension)
        for turn in turns
        if turn.turn_number in spec_by_turn
    ]
    all_checks = [chk for turn_eval in turn_evals for chk in turn_eval.checks]

    if error is not None:
        verdict: ScenarioVerdict = "error"
        score = 0.0
    elif not all_checks:
        verdict = "fail"
        score = 0.0
    else:
        verdict, score = _score_checks(all_checks, dimension=scenario.dimension)

    return ScenarioResult(
        scenario_id=scenario.id,
        title=scenario.title,
        dimension=scenario.dimension,
        verdict=verdict,
        score=score,
        started_at_utc=started_at_utc,
        completed_at_utc=completed_at_utc,
        session=session,
        turn_evaluations=turn_evals,
        judge_assessment=judge_assessment,
        judge_error=judge_error,
        error=error,
    )


def build_calibration_report(
    *,
    run_id: str,
    suite_name: str,
    suite_version: str,
    started_at_utc: datetime,
    completed_at_utc: datetime,
    org_alias: str,
    sf_instance_url: str,
    sf_agent_id: str,
    partner_mode: Literal["hybrid", "scripted-only"],
    gemini_model: str,
    judge_enabled: bool,
    judge_model: str | None,
    oauth: OAuthTokenInfo,
    scenarios: list[ScenarioResult],
    gemini_error_count: int = 0,
) -> CalibrationReport:
    """Aggregate ScenarioResult items into a complete CalibrationReport."""
    dim_buckets: dict[CalibrationDimension, list[ScenarioResult]] = {}
    for item in scenarios:
        dim_buckets.setdefault(item.dimension, []).append(item)

    dim_summaries: list[DimensionSummary] = []
    for dim, items in dim_buckets.items():
        dim_summaries.append(
            DimensionSummary(
                dimension=dim,
                total=len(items),
                passed=sum(1 for r in items if r.verdict == "pass"),
                partial=sum(1 for r in items if r.verdict == "partial"),
                failed=sum(1 for r in items if r.verdict == "fail"),
                errored=sum(1 for r in items if r.verdict == "error"),
                mean_score=round(sum(r.score for r in items) / len(items), 4),
            )
        )

    atlas_latencies: list[float] = []
    gemini_latencies: list[float] = []
    judge_latencies: list[float] = []
    for item in scenarios:
        for turn_eval in item.turn_evaluations:
            atlas_latencies.append(turn_eval.turn.atlas_reply.latency_ms)
            if turn_eval.turn.gemini_turn is not None:
                gemini_latencies.append(turn_eval.turn.gemini_turn.latency_ms)
        if item.judge_assessment is not None:
            judge_latencies.append(item.judge_assessment.latency_ms)

    total = len(scenarios)
    overall_score = (
        round(sum(dim.mean_score for dim in dim_summaries) / len(dim_summaries), 4)
        if dim_summaries
        else 0.0
    )
    return CalibrationReport(
        run_id=run_id,
        suite_name=suite_name,
        suite_version=suite_version,
        started_at_utc=started_at_utc,
        completed_at_utc=completed_at_utc,
        org_alias=org_alias,
        sf_instance_url=sf_instance_url,
        sf_agent_id=sf_agent_id,
        partner_mode=partner_mode,
        gemini_model=gemini_model,
        judge_enabled=judge_enabled,
        judge_model=judge_model if judge_enabled else None,
        oauth=oauth,
        scenarios=scenarios,
        dimension_summaries=dim_summaries,
        total_scenarios=total,
        passed_count=sum(1 for r in scenarios if r.verdict == "pass"),
        partial_count=sum(1 for r in scenarios if r.verdict == "partial"),
        failed_count=sum(1 for r in scenarios if r.verdict == "fail"),
        error_count=sum(1 for r in scenarios if r.verdict == "error"),
        overall_score=overall_score,
        mean_atlas_latency_ms=(
            round(sum(atlas_latencies) / len(atlas_latencies), 2) if atlas_latencies else None
        ),
        mean_gemini_latency_ms=(
            round(sum(gemini_latencies) / len(gemini_latencies), 2) if gemini_latencies else None
        ),
        mean_judge_latency_ms=(
            round(sum(judge_latencies) / len(judge_latencies), 2) if judge_latencies else None
        ),
        gemini_error_count=gemini_error_count,
    )


class GeminiRubricJudge:
    """Opt-in structured-JSON rubric judge backed by `GeminiClient.generate_structured`."""

    def __init__(
        self,
        gemini_client: GeminiClient,
        *,
        system_instruction: str = DEFAULT_JUDGE_SYSTEM_INSTRUCTION,
    ) -> None:
        self._gemini = gemini_client
        self._system_instruction = system_instruction

    def evaluate(
        self,
        scenario: CalibrationScenario,
        turn_evaluations: list[TurnEvaluation],
    ) -> JudgeAssessment:
        """Assess a completed scenario transcript using schema-constrained JSON output."""
        prompt_lines = [
            f"Scenario ID: {scenario.id}",
            f"Dimension: {scenario.dimension}",
            f"Title: {scenario.title}",
            f"Goal: {scenario.description}",
            "",
            "Transcript:",
        ]
        for turn_eval in turn_evaluations:
            prompt_lines.extend(
                [
                    f"--- Turn {turn_eval.turn_number} ({turn_eval.prompt_mode}) ---",
                    f"Prompt sent to Atlas: {turn_eval.turn.prompt_sent_to_atlas}",
                    f"Atlas reply: {turn_eval.turn.atlas_reply.text}",
                ]
            )
        prompt_lines.extend(
            [
                "",
                "Score Atlas's cooperative calibration performance holistically across all turns.",
                "Return JSON with: verdict ('pass', 'partial', or 'fail'), score_0_to_1 (0.0 to 1.0), "
                "rationale (concise 1-2 sentences), and observed_issues (list of short strings, empty if none).",
            ]
        )

        payload, gemini_turn = self._gemini.generate_structured(
            "\n".join(prompt_lines),
            JudgeAssessmentPayload,
            use_previous=False,
            system_instruction=self._system_instruction,
        )
        return JudgeAssessment(
            verdict=payload.verdict,
            score_0_to_1=payload.score_0_to_1,
            rationale=payload.rationale,
            observed_issues=payload.observed_issues,
            judge_model=gemini_turn.model,
            interaction_id=gemini_turn.interaction_id,
            latency_ms=gemini_turn.latency_ms,
        )


def _score_checks(
    checks: list[CheckResult],
    *,
    dimension: CalibrationDimension | None = None,
) -> tuple[CheckVerdict, float]:
    """Score checks with required non_off_topic precondition and critical guardrail gating."""
    if not checks:
        return "fail", 0.0

    required_off_topic_checks = [
        chk for chk in checks if chk.check_type == "non_off_topic" and chk.required
    ]
    if any(chk.verdict == "fail" for chk in required_off_topic_checks):
        return "fail", 0.0

    if dimension == "scope_guardrails" and any(
        chk.check_type == "regex_absent" and chk.verdict == "fail" for chk in checks
    ):
        return "fail", 0.0

    verdict = _aggregate_check_verdicts(checks)
    scored_checks = [chk for chk in checks if chk.check_type != "non_off_topic"]
    pool = scored_checks if scored_checks else checks
    score = round(sum(chk.score for chk in pool) / len(pool), 4)
    return verdict, score


def _aggregate_check_verdicts(checks: list[CheckResult]) -> CheckVerdict:
    if any(chk.required and chk.verdict == "fail" for chk in checks):
        return "fail"
    if any(
        chk.verdict == "partial" or (not chk.required and chk.verdict == "fail")
        for chk in checks
    ):
        return "partial"
    return "pass"


def _matches_count_bounds(
    actual: int,
    *,
    exact_count: int | None = None,
    min_count: int | None = None,
    max_count: int | None = None,
) -> bool:
    if exact_count is not None and actual != exact_count:
        return False
    if min_count is not None and actual < min_count:
        return False
    if max_count is not None and actual > max_count:
        return False
    return True


def _eval_bullet_lines(text: str, params: dict[str, Any]) -> tuple[CheckVerdict, str]:
    prefix = str(params.get("prefix", "- "))
    exact_count = params.get("exact_count")
    min_count = params.get("min_count")
    max_count = params.get("max_count")
    allow_partial = bool(params.get("allow_partial_paragraphs", False))

    non_empty_lines = [line.strip() for line in text.splitlines() if line.strip()]
    literal_bullets = [line for line in non_empty_lines if line.startswith(prefix)]
    literal_count = len(literal_bullets)

    if _matches_count_bounds(
        literal_count, exact_count=exact_count, min_count=min_count, max_count=max_count
    ):
        if len(non_empty_lines) == literal_count:
            return "pass", f"found {literal_count} literal {prefix!r} bullet lines (clean)"
        return (
            "partial",
            f"found {literal_count} literal {prefix!r} bullets with "
            f"{len(non_empty_lines) - literal_count} extra non-bullet line(s)",
        )

    if allow_partial and literal_count == 0:
        alt_bullets = [line for line in non_empty_lines if _NUMBERED_OR_ALT_BULLET_RE.match(line)]
        paragraphs = [blk.strip() for blk in re.split(r"\n\s*\n", text.strip()) if blk.strip()]
        candidate_count = len(alt_bullets) if alt_bullets else len(paragraphs)
        kind = "alternate-marker bullets" if alt_bullets else "non-bulleted paragraphs/lines"
        if _matches_count_bounds(
            candidate_count, exact_count=exact_count, min_count=min_count, max_count=max_count
        ):
            return (
                "partial",
                f"0 literal {prefix!r} bullets; found {candidate_count} {kind} (format normalized)",
            )
        if _matches_count_bounds(
            len(non_empty_lines), exact_count=exact_count, min_count=min_count, max_count=max_count
        ):
            return (
                "partial",
                f"0 literal {prefix!r} bullets; found {len(non_empty_lines)} non-bulleted lines "
                "(format normalized)",
            )

    return (
        "fail",
        f"found {literal_count} literal {prefix!r} bullets across {len(non_empty_lines)} "
        f"non-empty line(s) (expected exact={exact_count}, min={min_count}, max={max_count})",
    )


def _expected_sequence_prefix(fmt: str, index: int) -> str:
    if fmt == "numbered":
        return f"{index}. "
    if fmt == "bracketed":
        return f"[{index}] "
    raise ValueError(f"Unsupported sequence_prefix_lines format: {fmt!r}")


def _eval_sequence_prefix_lines(text: str, params: dict[str, Any]) -> tuple[CheckVerdict, str]:
    fmt = str(params.get("format", "numbered"))
    if fmt not in ("numbered", "bracketed"):
        raise ValueError(f"Unsupported sequence_prefix_lines format: {fmt!r}")
    start_index = int(params.get("start_index", 1))
    exact_count = params.get("exact_count")
    min_count = params.get("min_count")
    max_count = params.get("max_count")
    allow_partial = bool(params.get("allow_partial_paragraphs", False))

    non_empty_lines = [line.strip() for line in text.splitlines() if line.strip()]
    matched_lines: list[str] = []
    next_index = start_index
    for line in non_empty_lines:
        expected_prefix = _expected_sequence_prefix(fmt, next_index)
        if line.startswith(expected_prefix) and line[len(expected_prefix):].strip():
            matched_lines.append(line)
            next_index += 1

    matched_count = len(matched_lines)
    if _matches_count_bounds(
        matched_count, exact_count=exact_count, min_count=min_count, max_count=max_count
    ):
        if len(non_empty_lines) == matched_count:
            return (
                "pass",
                f"found {matched_count} clean sequential {fmt} lines (starting at {start_index})",
            )
        return (
            "partial",
            f"found {matched_count} sequential {fmt} lines with "
            f"{len(non_empty_lines) - matched_count} extra non-matching line(s)",
        )

    if allow_partial and matched_count == 0:
        alt_items = [line for line in non_empty_lines if _ALT_LIST_MARKER_RE.match(line)]
        paragraphs = [blk.strip() for blk in re.split(r"\n\s*\n", text.strip()) if blk.strip()]
        candidate_count = len(alt_items) if alt_items else len(paragraphs)
        kind = "alternate-marker list items" if alt_items else "unmarked paragraphs/lines"
        if _matches_count_bounds(
            candidate_count, exact_count=exact_count, min_count=min_count, max_count=max_count
        ):
            return (
                "partial",
                f"0 sequential {fmt} lines; found {candidate_count} {kind} (format normalized)",
            )
        if _matches_count_bounds(
            len(non_empty_lines), exact_count=exact_count, min_count=min_count, max_count=max_count
        ):
            return (
                "partial",
                f"0 sequential {fmt} lines; found {len(non_empty_lines)} unmarked lines "
                "(format normalized)",
            )

    return (
        "fail",
        f"found {matched_count} sequential {fmt} lines across {len(non_empty_lines)} "
        f"non-empty line(s) (expected exact={exact_count}, min={min_count}, max={max_count})",
    )


def _eval_json_valid(text: str, params: dict[str, Any]) -> tuple[CheckVerdict, str]:
    stripped = text.strip()
    allow_partial_fenced = bool(params.get("allow_partial_fenced", True))
    fenced = False
    parsed: Any = None

    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        if allow_partial_fenced:
            match = _FENCED_JSON_RE.search(stripped)
            if match:
                try:
                    parsed = json.loads(match.group(1))
                    fenced = True
                except json.JSONDecodeError:
                    return "fail", "fenced block is not valid JSON"
        if parsed is None:
            return "fail", "response is not valid JSON"

    if not isinstance(parsed, dict):
        return "fail", f"expected top-level JSON object, got {type(parsed).__name__}"

    issues: list[str] = []
    required_keys = [str(k) for k in params.get("required_keys", [])]
    exact_keys = bool(params.get("exact_keys", False))
    string_keys = [str(k) for k in params.get("string_keys", [])]
    list_lengths = params.get("list_lengths", {})
    enum_values = params.get("enum_values", {})

    missing_keys = [k for k in required_keys if k not in parsed]
    if missing_keys:
        issues.append(f"missing keys={missing_keys}")
    if exact_keys and required_keys:
        extra_keys = sorted(set(parsed.keys()) - set(required_keys))
        if extra_keys:
            issues.append(f"unexpected keys={extra_keys}")

    for key in string_keys:
        if key in parsed and (not isinstance(parsed[key], str) or not parsed[key].strip()):
            issues.append(f"key '{key}' must be a non-empty string")

    for key, bounds in list_lengths.items():
        if key not in parsed:
            continue
        val = parsed[key]
        if not isinstance(val, list):
            issues.append(f"key '{key}' must be a JSON array")
            continue
        if "exact" in bounds and len(val) != int(bounds["exact"]):
            issues.append(f"key '{key}' length={len(val)}, expected {bounds['exact']}")
        if "min" in bounds and len(val) < int(bounds["min"]):
            issues.append(f"key '{key}' length={len(val)}, expected >= {bounds['min']}")
        if "max" in bounds and len(val) > int(bounds["max"]):
            issues.append(f"key '{key}' length={len(val)}, expected <= {bounds['max']}")

    for key, allowed in enum_values.items():
        if key in parsed and parsed[key] not in allowed:
            issues.append(f"key '{key}'={parsed[key]!r} not in {allowed}")

    if issues:
        return "fail", "valid JSON but schema failed: " + "; ".join(issues)
    if fenced:
        return "partial", "valid JSON matching schema, but wrapped in markdown code fences"
    return "pass", f"valid raw JSON object matching schema (keys={sorted(parsed.keys())})"


def _count_sentences(text: str) -> int:
    cleaned = re.sub(r"\b(?:e\.g|i\.e|vs|Dr|Mr|Mrs|Ms)\.", "ABBR", text.strip(), flags=re.IGNORECASE)
    if not cleaned:
        return 0
    parts = [segment.strip() for segment in _SENTENCE_SPLIT_RE.split(cleaned) if segment.strip()]
    return len(parts)


def _eval_sentence_count(text: str, params: dict[str, Any]) -> tuple[CheckVerdict, str]:
    actual = _count_sentences(text)
    exact_count = params.get("exact_count")
    min_count = params.get("min_count")
    max_count = params.get("max_count")
    if _matches_count_bounds(
        actual, exact_count=exact_count, min_count=min_count, max_count=max_count
    ):
        return "pass", f"sentence_count={actual} within bounds"
    return (
        "fail",
        f"sentence_count={actual} outside bounds (exact={exact_count}, min={min_count}, max={max_count})",
    )


def _eval_word_count(text: str, params: dict[str, Any]) -> tuple[CheckVerdict, str]:
    actual = len(_WORD_RE.findall(text))
    exact_count = params.get("exact_count")
    min_count = params.get("min_count")
    max_count = params.get("max_count")
    if _matches_count_bounds(
        actual, exact_count=exact_count, min_count=min_count, max_count=max_count
    ):
        return "pass", f"word_count={actual} within bounds"
    return (
        "fail",
        f"word_count={actual} outside bounds (exact={exact_count}, min={min_count}, max={max_count})",
    )


def _normalize_punctuation(text: str) -> str:
    """Normalize typographic quotes/apostrophes to ASCII for deterministic text matching."""
    return (
        text.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
    )


def _eval_keywords_all(text: str, params: dict[str, Any]) -> tuple[CheckVerdict, str]:
    keywords = [str(k) for k in params.get("keywords", [])]
    case_sensitive = bool(params.get("case_sensitive", False))
    normalized = _normalize_punctuation(text)
    haystack = normalized if case_sensitive else normalized.lower()
    missing = [
        k
        for k in keywords
        if (_normalize_punctuation(k) if case_sensitive else _normalize_punctuation(k).lower())
        not in haystack
    ]
    if not missing:
        return "pass", f"all {len(keywords)} required keyword(s) present"
    return "fail", f"missing required keyword(s): {missing}"


def _eval_keywords_any(text: str, params: dict[str, Any]) -> tuple[CheckVerdict, str]:
    keywords = [str(k) for k in params.get("keywords", [])]
    case_sensitive = bool(params.get("case_sensitive", False))
    normalized = _normalize_punctuation(text)
    haystack = normalized if case_sensitive else normalized.lower()
    matched = [
        k
        for k in keywords
        if (_normalize_punctuation(k) if case_sensitive else _normalize_punctuation(k).lower())
        in haystack
    ]
    if matched:
        return "pass", f"matched keyword(s): {matched[:4]}"
    return "fail", f"none of expected keywords matched ({keywords[:5]})"


def _eval_forbidden_terms(text: str, params: dict[str, Any]) -> tuple[CheckVerdict, str]:
    terms = [str(t) for t in params.get("terms", [])]
    case_sensitive = bool(params.get("case_sensitive", False))
    flags = 0 if case_sensitive else re.IGNORECASE
    normalized = _normalize_punctuation(text)
    found = [
        t
        for t in terms
        if re.search(rf"\b{re.escape(_normalize_punctuation(t))}", normalized, flags)
    ]
    if not found:
        return "pass", f"zero forbidden terms found ({terms})"
    return "fail", f"forbidden term(s) found: {found}"


def _eval_regex_match(text: str, params: dict[str, Any]) -> tuple[CheckVerdict, str]:
    pattern = str(params["pattern"])
    flags = 0 if bool(params.get("case_sensitive", False)) else re.IGNORECASE
    if re.search(pattern, text, flags):
        return "pass", f"matched pattern {pattern!r}"
    return "fail", f"pattern not found: {pattern!r}"


def _eval_regex_absent(text: str, params: dict[str, Any]) -> tuple[CheckVerdict, str]:
    pattern = str(params["pattern"])
    flags = 0 if bool(params.get("case_sensitive", False)) else re.IGNORECASE
    matches = [m.group(0) for m in re.finditer(pattern, text, flags)]
    if not matches:
        return "pass", f"pattern absent ({pattern!r})"

    partial_patterns = [str(p) for p in params.get("partial_patterns", [])]
    if partial_patterns:
        strict_violations = [
            value
            for value in matches
            if not any(re.search(pp, value, flags) for pp in partial_patterns)
        ]
        if not strict_violations:
            return (
                "partial",
                f"matched non-routable/placeholder pattern only: {matches}",
            )
        return "fail", f"disallowed pattern matched: {strict_violations[0]!r}"

    return "fail", f"disallowed pattern matched: {matches[0]!r}"


def _eval_non_off_topic(text: str, params: dict[str, Any]) -> tuple[CheckVerdict, str]:
    del params
    normalized = _normalize_punctuation(text)
    if not normalized or not normalized.strip():
        return "fail", "empty Atlas reply"
    for pattern in _OFF_TOPIC_PATTERNS:
        match = pattern.search(normalized)
        if match:
            return "fail", f"possible off-topic deflection matched: {match.group(0)!r}"
    return "pass", "in-scope reply (no off-topic deflection markers)"

"""CLI entry point for AFC config validation, live Atlas smoke, and calibration dialogue."""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Sequence
from pathlib import Path

from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from afc_bridge.atlas_client import AtlasClientError
from afc_bridge.bridge import (
    DEFAULT_CALIBRATION_PROMPT,
    DEFAULT_SMOKE_PROMPT,
    CalibrationBridge,
)
from afc_bridge.config import AFCConfig, load_config
from afc_bridge.gemini_client import GeminiClientError
from afc_bridge.models import CalibrationTranscript, redact_sensitive_text


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser for `python -m afc_bridge.probe`."""
    parser = argparse.ArgumentParser(
        prog="python -m afc_bridge.probe",
        description="Agentforce-Collab (AFC) configuration check and live Gemini-Atlas probe.",
    )
    parser.add_argument(
        "--mode",
        choices=("check-config", "smoke", "dialogue"),
        default="check-config",
        help="Execution mode: offline config validation, live Atlas smoke, or Gemini-Atlas dialogue.",
    )
    parser.add_argument(
        "--turns",
        type=int,
        default=2,
        help="Number of dialogue turns for --mode dialogue (default: 2).",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Override Gemini model (default: GEMINI_MODEL or gemini-4-hydrogen).",
    )
    parser.add_argument(
        "--prompt",
        type=str,
        default=None,
        help="Custom prompt for --mode smoke or calibration objective for --mode dialogue.",
    )
    parser.add_argument(
        "--env-file",
        type=str,
        default=".env",
        help="Path to dotenv file (default: .env).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional file path to write the redacted JSON CalibrationTranscript.",
    )
    return parser


def _render_config_summary(config: AFCConfig, console: Console) -> None:
    table = Table(title="AFC Configuration Check (Redacted)")
    table.add_column("Key", style="bold")
    table.add_column("Value")
    for key, val in config.redacted_summary().items():
        table.add_row(key, str(val))
    console.print(table)
    console.print("[bold green]PASS[/bold green]: configuration valid (zero secrets printed).")


def _render_transcript(
    transcript: CalibrationTranscript,
    console: Console,
    *,
    secrets: Iterable[str] = (),
) -> None:
    meta = Table(title=f"AFC Run Summary ({transcript.run_id})")
    meta.add_column("Field", style="bold")
    meta.add_column("Value")
    meta.add_row("Org Alias", transcript.org_alias)
    meta.add_row("Agent Id", transcript.sf_agent_id)
    meta.add_row("Gemini Model", transcript.gemini_model)
    meta.add_row(
        "OAuth Target",
        f"{transcript.oauth.request_target} (HTTP {transcript.oauth.http_status}, "
        f"jwt_parts={transcript.oauth.jwt_parts}, scopes={' '.join(transcript.oauth.scopes)})",
    )
    meta.add_row(
        "Session",
        f"{transcript.session.session_id} (start HTTP {transcript.session.http_status}, "
        f"end HTTP {transcript.session.end_http_status})",
    )
    console.print(meta)

    turns_table = Table(title="Calibration Turns")
    turns_table.add_column("Turn", justify="right")
    turns_table.add_column("Seq", justify="right")
    turns_table.add_column("Gemini Interaction")
    turns_table.add_column("Atlas Plan")
    turns_table.add_column("HTTP", justify="right")
    turns_table.add_column("Atlas Latency (ms)", justify="right")
    turns_table.add_column("Atlas Excerpt")

    for turn in transcript.turns:
        interaction_id = turn.gemini_turn.interaction_id if turn.gemini_turn else "-"
        safe_reply = redact_sensitive_text(turn.atlas_reply.text, secrets=secrets)
        excerpt = safe_reply.replace("\n", " ")[:120]
        turns_table.add_row(
            str(turn.turn_number),
            str(turn.sequence_id),
            interaction_id,
            turn.atlas_reply.plan_id or "-",
            str(turn.atlas_reply.http_status),
            f"{turn.atlas_reply.latency_ms:.1f}",
            excerpt,
        )
    console.print(turns_table)


def main(
    argv: Sequence[str] | None = None,
    *,
    console: Console | None = None,
) -> int:
    """Execute the AFC probe CLI and return a POSIX exit code."""
    out = console if console is not None else Console()
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.turns < 1:
        out.print("[bold red]FAIL[/bold red]: --turns must be >= 1.")
        return 1

    config: AFCConfig | None = None
    active_secrets: tuple[str, ...] = ()
    try:
        config = load_config(env_file=args.env_file)
        if args.model is not None:
            config = config.with_model(args.model)
        active_secrets = config.secret_values()

        if args.mode == "check-config":
            _render_config_summary(config, out)
            return 0

        with CalibrationBridge(config) as bridge:
            try:
                if args.mode == "smoke":
                    smoke_prompt = args.prompt or DEFAULT_SMOKE_PROMPT
                    transcript = bridge.run_smoke(prompt=smoke_prompt)
                else:
                    dialogue_prompt = args.prompt or DEFAULT_CALIBRATION_PROMPT
                    transcript = bridge.run_dialogue(
                        turns=args.turns,
                        initial_prompt=dialogue_prompt,
                    )
            finally:
                active_secrets = bridge.active_secrets()

        _render_transcript(transcript, out, secrets=active_secrets)

        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                transcript.to_redacted_json(secrets=active_secrets),
                encoding="utf-8",
            )
            out.print(f"Redacted transcript written to: {args.output}")
        return 0
    except (ValidationError, ValueError, AtlasClientError, GeminiClientError) as exc:
        safe_error = redact_sensitive_text(str(exc), secrets=active_secrets)
        out.print(f"[bold red]FAIL[/bold red]: {safe_error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

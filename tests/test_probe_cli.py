"""Offline unit tests for afc_bridge.probe CLI."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from rich.console import Console

from afc_bridge.models import (
    AtlasReply,
    AtlasSession,
    CalibrationTranscript,
    CalibrationTurn,
    OAuthTokenInfo,
)
from afc_bridge.probe import _render_transcript, build_parser, main

DEMO_SF_URL = "https://example-dev-ed.develop.my.salesforce.com"


def _write_temp_env(directory: str) -> tuple[Path, dict[str, str]]:
    values = {
        "GEMINI_API_KEY": "fake-gemini-cli-secret-1111",
        "SALESFORCE_ORG_ALIAS": "demo-calibration-org",
        "SF_INSTANCE_URL": DEMO_SF_URL,
        "SF_AGENT_ID": "0Xx000000000001AAA",
        "SF_CLIENT_ID": "fake-client-id-cli-secret-2222",
        "SF_CLIENT_SECRET": "fake-client-secret-cli-secret-3333",
    }
    env_path = Path(directory) / ".env"
    env_path.write_text(
        "\n".join(f"{k}={v}" for k, v in values.items()) + "\n",
        encoding="utf-8",
    )
    return env_path, values


class TestProbeCLI(unittest.TestCase):
    def test_parser_defaults_and_custom_flags(self) -> None:
        parser = build_parser()
        defaults = parser.parse_args([])
        self.assertEqual(defaults.mode, "check-config")
        self.assertEqual(defaults.turns, 2)
        self.assertIsNone(defaults.model)
        self.assertIsNone(defaults.output)

        custom = parser.parse_args(
            ["--mode", "dialogue", "--turns", "3", "--model", "gemini-4-argon", "--output", "out.json"]
        )
        self.assertEqual(custom.mode, "dialogue")
        self.assertEqual(custom.turns, 3)
        self.assertEqual(custom.model, "gemini-4-argon")
        self.assertEqual(custom.output, Path("out.json"))

    def test_check_config_mode_passes_without_printing_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path, values = _write_temp_env(tmpdir)
            buf = io.StringIO()
            console = Console(file=buf, force_terminal=False, color_system=None)

            with patch.dict(os.environ, {}, clear=True):
                rc = main(["--mode", "check-config", "--env-file", str(env_path)], console=console)

            output = buf.getvalue()
            self.assertEqual(rc, 0)
            self.assertIn("PASS", output)
            self.assertIn("demo-calibration-org", output)
            for key in ("GEMINI_API_KEY", "SF_CLIENT_ID", "SF_CLIENT_SECRET"):
                self.assertNotIn(values[key], output)

    def test_check_config_rejects_deprecated_model_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path, values = _write_temp_env(tmpdir)
            buf = io.StringIO()
            console = Console(file=buf, force_terminal=False, color_system=None)

            with patch.dict(os.environ, {}, clear=True):
                rc = main(
                    [
                        "--mode",
                        "check-config",
                        "--env-file",
                        str(env_path),
                        "--model",
                        "gemini-2.5-flash",
                    ],
                    console=console,
                )

            output = buf.getvalue()
            self.assertEqual(rc, 1)
            self.assertIn("FAIL", output)
            self.assertIn("Gemini model", output)
            for key in ("GEMINI_API_KEY", "SF_CLIENT_ID", "SF_CLIENT_SECRET"):
                self.assertNotIn(values[key], output)

    def test_render_transcript_redacts_atlas_reply_secrets_and_bearer_tokens(self) -> None:
        now = datetime.now(timezone.utc)
        live_secret = "live-opaque-access-token-secret-888"
        transcript = CalibrationTranscript(
            run_id="run-probe-redact",
            started_at_utc=now,
            completed_at_utc=now,
            org_alias="demo-calibration-org",
            sf_instance_url=DEMO_SF_URL,
            sf_agent_id="0Xx000000000001AAA",
            gemini_model="gemini-4-hydrogen",
            initial_prompt="Test",
            oauth=OAuthTokenInfo(
                request_target=f"{DEMO_SF_URL}/services/oauth2/token",
                http_status=200,
                token_type="Bearer",
                jwt_parts=3,
                is_jwt=True,
                scopes=["sfap_api"],
                issued_at_utc=now,
            ),
            session=AtlasSession(
                session_id="sess-probe-1",
                external_session_key="ext-probe-1",
                agent_id="0Xx000000000001AAA",
                request_target="https://api.salesforce.com/einstein/ai-agent/v1/agents/0Xx000000000001AAA/sessions",
                http_status=200,
                started_at_utc=now,
                ended_at_utc=now,
                end_http_status=200,
                end_reason="UserRequest",
            ),
            turns=[
                CalibrationTurn(
                    turn_number=1,
                    sequence_id=1,
                    prompt_sent_to_atlas="Test",
                    gemini_turn=None,
                    atlas_reply=AtlasReply(
                        session_id="sess-probe-1",
                        sequence_id=1,
                        request_target="https://api.salesforce.com/einstein/ai-agent/v1/sessions/sess-probe-1/messages",
                        http_status=200,
                        plan_id="plan-1",
                        message_type="Inform",
                        text=f"Echo Bearer 00D000000000001!AQEAQSecretTok and {live_secret}",
                        latency_ms=100.0,
                        received_at_utc=now,
                    ),
                )
            ],
        )
        buf = io.StringIO()
        console = Console(file=buf, force_terminal=False, color_system=None, width=200)
        _render_transcript(transcript, console, secrets=(live_secret,))
        output = buf.getvalue()
        self.assertNotIn("AQEAQSecretTok", output)
        self.assertNotIn(live_secret, output)
        self.assertIn("[REDACTED]", output)

    def test_smoke_mode_passes_live_active_secrets_to_output_and_render(self) -> None:
        now = datetime.now(timezone.utc)
        live_secret = "live-session-token-secret-999"
        transcript = CalibrationTranscript(
            run_id="run-smoke-live",
            started_at_utc=now,
            completed_at_utc=now,
            org_alias="demo-calibration-org",
            sf_instance_url=DEMO_SF_URL,
            sf_agent_id="0Xx000000000001AAA",
            gemini_model="gemini-4-hydrogen",
            initial_prompt="Test",
            oauth=OAuthTokenInfo(
                request_target=f"{DEMO_SF_URL}/services/oauth2/token",
                http_status=200,
                token_type="Bearer",
                jwt_parts=3,
                is_jwt=True,
                scopes=["sfap_api"],
                issued_at_utc=now,
            ),
            session=AtlasSession(
                session_id="sess-smoke-1",
                external_session_key="ext-smoke-1",
                agent_id="0Xx000000000001AAA",
                request_target="https://api.salesforce.com/einstein/ai-agent/v1/agents/0Xx000000000001AAA/sessions",
                http_status=200,
                started_at_utc=now,
                ended_at_utc=now,
                end_http_status=200,
                end_reason="UserRequest",
            ),
            turns=[
                CalibrationTurn(
                    turn_number=1,
                    sequence_id=1,
                    prompt_sent_to_atlas="Test",
                    gemini_turn=None,
                    atlas_reply=AtlasReply(
                        session_id="sess-smoke-1",
                        sequence_id=1,
                        request_target="https://api.salesforce.com/einstein/ai-agent/v1/sessions/sess-smoke-1/messages",
                        http_status=200,
                        plan_id="plan-1",
                        message_type="Inform",
                        text=f"Reply containing {live_secret}",
                        latency_ms=100.0,
                        received_at_utc=now,
                    ),
                )
            ],
        )

        class _FakeBridge:
            def __init__(self, cfg):
                self._cfg = cfg

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return None

            def run_smoke(self, prompt: str):
                return transcript

            def active_secrets(self) -> tuple[str, ...]:
                return self._cfg.secret_values() + (live_secret,)

        with tempfile.TemporaryDirectory() as tmpdir:
            env_path, _ = _write_temp_env(tmpdir)
            out_path = Path(tmpdir) / "out.json"
            buf = io.StringIO()
            console = Console(file=buf, force_terminal=False, color_system=None, width=200)
            with patch.dict(os.environ, {}, clear=True):
                with patch("afc_bridge.probe.CalibrationBridge", _FakeBridge):
                    rc = main(
                        [
                            "--mode",
                            "smoke",
                            "--env-file",
                            str(env_path),
                            "--output",
                            str(out_path),
                        ],
                        console=console,
                    )
            self.assertEqual(rc, 0)
            self.assertNotIn(live_secret, buf.getvalue())
            self.assertNotIn(live_secret, out_path.read_text(encoding="utf-8"))

    def test_rejects_non_positive_turns(self) -> None:
        buf = io.StringIO()
        console = Console(file=buf, force_terminal=False, color_system=None)
        rc = main(["--mode", "check-config", "--turns", "0"], console=console)
        self.assertEqual(rc, 1)
        self.assertIn("--turns", buf.getvalue())


if __name__ == "__main__":
    unittest.main()

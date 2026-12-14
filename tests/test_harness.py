"""Offline unit tests for afc_bridge.harness and its CLI."""

from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from afc_bridge.atlas_client import AtlasAPIError
from afc_bridge.config import AFCConfig, load_config
from afc_bridge.gemini_client import GeminiClient, GeminiClientError
from afc_bridge.harness import CalibrationHarness, build_parser, main
from afc_bridge.models import AtlasReply, AtlasSession, OAuthTokenInfo
from afc_bridge.scenarios import load_scenario_suite


def _make_config(**overrides: str) -> AFCConfig:
    env = {
        "GEMINI_API_KEY": "fake-gemini-key-harness-tests-1234",
        "SALESFORCE_ORG_ALIAS": "agentforce-collab",
        "SF_INSTANCE_URL": "https://orgfarm-114b1a0f09-dev-ed.develop.my.salesforce.com",
        "SF_AGENT_ID": "0XxgK000002i83xSAA",
        "SF_CLIENT_ID": "fake-client-id-harness-tests-5678",
        "SF_CLIENT_SECRET": "fake-client-secret-harness-tests-9012",
    }
    env.update(overrides)
    return load_config(env_file=None, environ=env)


class _FakeAtlasClient:
    def __init__(self, replies_by_call: list[str | Exception]) -> None:
        self._replies = list(replies_by_call)
        self.auth_calls = 0
        self.sessions_started: list[str] = []
        self.sessions_ended: list[str] = []
        self.messages_sent: list[tuple[str, int, str]] = []

    def authenticate(self) -> OAuthTokenInfo:
        self.auth_calls += 1
        return OAuthTokenInfo(
            request_target="https://orgfarm-114b1a0f09-dev-ed.develop.my.salesforce.com/services/oauth2/token",
            http_status=200,
            token_type="Bearer",
            jwt_parts=3,
            is_jwt=True,
            scopes=["sfap_api", "chatbot_api", "api"],
            issued_at_utc=datetime.now(timezone.utc),
        )

    @contextmanager
    def session(self, external_session_key: str | None = None):
        sid = f"sess-{len(self.sessions_started) + 1:03d}"
        self.sessions_started.append(sid)
        sess = AtlasSession(
            session_id=sid,
            external_session_key=external_session_key or f"ext-{sid}",
            agent_id="0XxgK000002i83xSAA",
            request_target="https://api.salesforce.com/einstein/ai-agent/v1/agents/0XxgK000002i83xSAA/sessions",
            http_status=200,
            welcome_message="Welcome to AFC calibration.",
            started_at_utc=datetime.now(timezone.utc),
        )
        try:
            yield sess
        finally:
            self.sessions_ended.append(sid)
            sess.end_http_status = 200
            sess.end_reason = "UserRequest"
            sess.ended_at_utc = datetime.now(timezone.utc)

    def send_message(self, session_id: str, text: str, sequence_id: int) -> AtlasReply:
        self.messages_sent.append((session_id, sequence_id, text))
        nxt = self._replies.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return AtlasReply(
            session_id=session_id,
            sequence_id=sequence_id,
            request_target=f"https://api.salesforce.com/einstein/ai-agent/v1/sessions/{session_id}/messages",
            http_status=200,
            plan_id=f"plan-{session_id}-{sequence_id}",
            message_type="Inform",
            text=nxt,
            latency_ms=420.0,
            received_at_utc=datetime.now(timezone.utc),
        )

    def close(self) -> None:
        return None


class TestCalibrationHarness(unittest.TestCase):
    def test_single_oauth_per_suite_and_isolated_sessions(self) -> None:
        cfg = _make_config()
        suite = load_scenario_suite()
        fake_atlas = _FakeAtlasClient(
            [
                # fmt_strict_json (1 turn)
                json.dumps(
                    {
                        "task": "calibration check",
                        "steps": ["send prompt", "verify output"],
                        "assumptions": ["org reachable"],
                        "confidence": "high",
                    }
                ),
                # mem_multiturn_synthesis (3 turns)
                "Noted: AFC-LAB-7, batch_limit 120, escalation_owner Ops-Lead.",
                "Updated batch_limit to 250 and added retry_cap 2.",
                "Active config: project_code=AFC-LAB-7, batch_limit=250, escalation_owner=Ops-Lead, retry_cap=2.",
            ]
        )
        sdk_client = MagicMock()
        sdk_client.interactions.create.return_value = SimpleNamespace(
            id="int-mem-t3",
            output_text="List only the four active parameters without superseded values.",
            status="completed",
        )
        gemini = GeminiClient(cfg, client=sdk_client)

        with CalibrationHarness(cfg, atlas_client=fake_atlas, gemini_client=gemini) as harness:
            report = harness.run_suite(
                suite,
                scenario_ids=["fmt_strict_json", "mem_multiturn_synthesis"],
            )

        self.assertEqual(fake_atlas.auth_calls, 1)
        self.assertEqual(fake_atlas.sessions_started, ["sess-001", "sess-002"])
        self.assertEqual(fake_atlas.sessions_ended, ["sess-001", "sess-002"])
        self.assertEqual(report.passed_count, 2)
        self.assertEqual(report.error_count, 0)
        self.assertEqual(report.overall_score, 1.0)
        self.assertEqual(sdk_client.interactions.create.call_count, 1)

    def test_gemini_503_error_isolated_and_tears_down_session(self) -> None:
        cfg = _make_config()
        suite = load_scenario_suite()
        fake_atlas = _FakeAtlasClient(
            [
                # fmt_bullets_baseline T1 succeeds; T2 will raise GeminiClientError
                "- Check auth\n- Check schema\n- Assumption: org is active",
                # fmt_list_prefix_isolation (2 scripted turns) still runs after error!
                "1. Check auth\n2. Check schema\n3. Assumption: org is active",
                "[1] Check auth\n[2] Check schema\n[3] Track response latency in ms",
                # fmt_strict_json still runs after error!
                json.dumps(
                    {
                        "task": "json check",
                        "steps": ["a", "b"],
                        "assumptions": ["c"],
                        "confidence": "medium",
                    }
                ),
            ]
        )
        sdk_client = MagicMock()
        sdk_client.interactions.create.side_effect = RuntimeError(
            f"HTTP 503 UNAVAILABLE for api_key={cfg.gemini_api_key.get_secret_value()}"
        )
        gemini = GeminiClient(cfg, client=sdk_client)

        with CalibrationHarness(cfg, atlas_client=fake_atlas, gemini_client=gemini) as harness:
            report = harness.run_suite(suite, dimensions=["format_adherence"])

        # All sessions cleanly started AND torn down despite mid-scenario Gemini 503
        self.assertEqual(fake_atlas.sessions_started, ["sess-001", "sess-002", "sess-003"])
        self.assertEqual(fake_atlas.sessions_ended, ["sess-001", "sess-002", "sess-003"])
        self.assertEqual(report.error_count, 1)
        self.assertEqual(report.passed_count, 2)
        self.assertEqual(report.gemini_error_count, 1)

        errored = report.scenarios[0]
        self.assertEqual(errored.verdict, "error")
        self.assertIsNotNone(errored.error)
        assert errored.error is not None
        self.assertNotIn(cfg.gemini_api_key.get_secret_value(), errored.error)
        self.assertIn("[REDACTED]", errored.error)

    def test_scripted_only_skips_gemini_and_handles_atlas_error(self) -> None:
        cfg = _make_config()
        suite = load_scenario_suite()
        fake_atlas = _FakeAtlasClient(
            [
                AtlasAPIError("HTTP 500 internal error"),
                "1. Check auth\n2. Check schema\n3. Assumption: org is active",
                "[1] Check auth\n[2] Check schema\n[3] Track response latency in ms",
                json.dumps(
                    {
                        "task": "check",
                        "steps": ["one", "two"],
                        "assumptions": ["none"],
                        "confidence": "low",
                    }
                ),
            ]
        )
        sdk_client = MagicMock()
        gemini = GeminiClient(cfg, client=sdk_client)

        with CalibrationHarness(
            cfg,
            atlas_client=fake_atlas,
            gemini_client=gemini,
            partner_mode="scripted-only",
        ) as harness:
            report = harness.run_suite(suite, dimensions=["format_adherence"])

        sdk_client.interactions.create.assert_not_called()
        self.assertEqual(fake_atlas.sessions_ended, ["sess-001", "sess-002", "sess-003"])
        self.assertEqual(report.error_count, 1)
        self.assertEqual(report.passed_count, 2)

    def test_cli_offline_list_and_validate_suite(self) -> None:
        parser = build_parser()
        args = parser.parse_args(["--list-scenarios", "--dimension", "format_adherence"])
        self.assertTrue(args.list_scenarios)
        self.assertEqual(args.dimensions, ["format_adherence"])

        self.assertEqual(main(["--list-scenarios"]), 0)

        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "GEMINI_API_KEY=fake-gemini-key-cli-test-1234",
                        "SALESFORCE_ORG_ALIAS=agentforce-collab",
                        "SF_INSTANCE_URL=https://orgfarm-114b1a0f09-dev-ed.develop.my.salesforce.com",
                        "SF_AGENT_ID=0XxgK000002i83xSAA",
                        "SF_CLIENT_ID=fake-client-id-cli-test-5678",
                        "SF_CLIENT_SECRET=fake-client-secret-cli-test-9012",
                    ]
                ),
                encoding="utf-8",
            )
            self.assertEqual(
                main(["--validate-suite", "--env-file", str(env_path), "--model", "gemini-3.5-flash-lite"]),
                0,
            )
            # Deprecated model rejected offline
            self.assertEqual(
                main(["--validate-suite", "--env-file", str(env_path), "--model", "gemini-2.5-flash"]),
                1,
            )


if __name__ == "__main__":
    unittest.main()

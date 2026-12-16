"""Offline unit tests for afc_bridge.bridge."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

import requests

from afc_bridge.atlas_client import AtlasAPIError, AtlasClient
from afc_bridge.bridge import CalibrationBridge
from afc_bridge.config import AFCConfig, load_config
from afc_bridge.gemini_client import GeminiClient

FAKE_JWT = "eyJhbGciOiJSUzI1NiJ9.eyJzY3AiOiJzZmFwX2FwaSJ9.signatureBridgeXYZ"


def _make_config() -> AFCConfig:
    return load_config(
        env_file=None,
        environ={
            "GEMINI_API_KEY": "fake-gemini-key-bridge-tests-1234",
            "SALESFORCE_ORG_ALIAS": "demo-calibration-org",
            "SF_INSTANCE_URL": "https://example-dev-ed.develop.my.salesforce.com",
            "SF_AGENT_ID": "0Xx000000000001AAA",
            "SF_CLIENT_ID": "fake-client-id-bridge-tests-5678",
            "SF_CLIENT_SECRET": "fake-client-secret-bridge-tests-9012",
        },
    )


def _mock_http_response(status_code: int, payload: dict) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.headers = {"content-type": "application/json"}
    resp.text = json.dumps(payload)
    resp.json.return_value = payload
    return resp


class TestCalibrationBridge(unittest.TestCase):
    def test_multi_turn_dialogue_and_zero_token_transcript(self) -> None:
        cfg = _make_config()
        http = MagicMock(spec=requests.Session)
        http.post.side_effect = [
            _mock_http_response(
                200,
                {"access_token": FAKE_JWT, "token_type": "Bearer", "scope": "sfap_api api"},
            ),
            _mock_http_response(
                200,
                {
                    "sessionId": "sess-bridge-1",
                    "messages": [{"type": "Inform", "message": "AFC Calibration Agent initialized."}],
                },
            ),
            _mock_http_response(
                200,
                {
                    "messages": [
                        {"type": "Inform", "planId": "plan-1", "message": "Reply turn 1."}
                    ]
                },
            ),
            _mock_http_response(
                200,
                {
                    "messages": [
                        {"type": "Inform", "planId": "plan-2", "message": "Reply turn 2."}
                    ]
                },
            ),
        ]
        http.delete.return_value = _mock_http_response(200, {})

        sdk_client = MagicMock()
        sdk_client.interactions.create.side_effect = [
            SimpleNamespace(id="int-t1", output_text="Gemini prompt 1", status="completed"),
            SimpleNamespace(id="int-t2", output_text="Gemini prompt 2", status="completed"),
        ]

        atlas = AtlasClient(cfg, http_session=http)
        gemini = GeminiClient(cfg, client=sdk_client)
        bridge = CalibrationBridge(cfg, atlas_client=atlas, gemini_client=gemini)

        transcript = bridge.run_dialogue(turns=2, initial_prompt="Calibrate format adherence.")

        self.assertEqual(transcript.status, "completed")
        self.assertEqual(len(transcript.turns), 2)
        self.assertEqual(transcript.session.session_id, "sess-bridge-1")
        self.assertEqual(transcript.session.end_http_status, 200)
        self.assertEqual(transcript.turns[0].sequence_id, 1)
        self.assertEqual(transcript.turns[1].sequence_id, 2)
        self.assertEqual(transcript.turns[0].atlas_reply.plan_id, "plan-1")
        self.assertEqual(transcript.turns[1].atlas_reply.plan_id, "plan-2")
        self.assertIsNone(transcript.turns[0].gemini_turn.previous_interaction_id)
        self.assertEqual(transcript.turns[1].gemini_turn.previous_interaction_id, "int-t1")
        http.delete.assert_called_once()

        self.assertIn(FAKE_JWT, bridge.active_secrets())
        serialized = transcript.to_redacted_json(secrets=bridge.active_secrets())
        parsed = json.loads(serialized)
        self.assertEqual(parsed["org_alias"], "demo-calibration-org")
        self.assertEqual(len(parsed["turns"]), 2)
        self.assertNotIn(FAKE_JWT, serialized)
        for secret in cfg.secret_values():
            self.assertNotIn(secret, serialized)

    def test_dialogue_tears_down_atlas_session_when_turn_fails(self) -> None:
        cfg = _make_config()
        http = MagicMock(spec=requests.Session)
        http.post.side_effect = [
            _mock_http_response(200, {"access_token": FAKE_JWT, "token_type": "Bearer"}),
            _mock_http_response(200, {"sessionId": "sess-fail-1", "messages": []}),
            _mock_http_response(500, {"errorCode": "INTERNAL_ERROR", "message": "Atlas fault"}),
        ]
        http.delete.return_value = _mock_http_response(200, {})

        sdk_client = MagicMock()
        sdk_client.interactions.create.return_value = SimpleNamespace(
            id="int-fail-1", output_text="Turn 1 prompt", status="completed"
        )

        bridge = CalibrationBridge(
            cfg,
            atlas_client=AtlasClient(cfg, http_session=http),
            gemini_client=GeminiClient(cfg, client=sdk_client),
        )
        with self.assertRaises(AtlasAPIError):
            bridge.run_dialogue(turns=2)

        http.delete.assert_called_once()
        self.assertIn("sess-fail-1", http.delete.call_args.args[0])

    def test_run_smoke_skips_gemini_and_closes_session(self) -> None:
        cfg = _make_config()
        http = MagicMock(spec=requests.Session)
        http.post.side_effect = [
            _mock_http_response(200, {"access_token": FAKE_JWT, "token_type": "Bearer"}),
            _mock_http_response(200, {"sessionId": "sess-smoke-1", "messages": []}),
            _mock_http_response(
                200,
                {"messages": [{"type": "Inform", "planId": "plan-s1", "message": "Ready."}]},
            ),
        ]
        http.delete.return_value = _mock_http_response(200, {})

        sdk_client = MagicMock()
        bridge = CalibrationBridge(
            cfg,
            atlas_client=AtlasClient(cfg, http_session=http),
            gemini_client=GeminiClient(cfg, client=sdk_client),
        )
        transcript = bridge.run_smoke(prompt="Verify readiness.")

        self.assertEqual(len(transcript.turns), 1)
        self.assertIsNone(transcript.turns[0].gemini_turn)
        self.assertEqual(transcript.turns[0].atlas_reply.plan_id, "plan-s1")
        sdk_client.interactions.create.assert_not_called()
        http.delete.assert_called_once()


if __name__ == "__main__":
    unittest.main()

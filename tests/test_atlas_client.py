"""Offline unit tests for afc_bridge.atlas_client."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock

import requests

from afc_bridge.atlas_client import (
    AtlasAPIError,
    AtlasAuthenticationError,
    AtlasClient,
)
from afc_bridge.config import AFCConfig, load_config

FAKE_JWT = "eyJhbGciOiJSUzI1NiJ9.eyJzY3AiOiJzZmFwX2FwaSJ9.signaturePartXYZ123"
FAKE_OPAQUE = "00D000000000001!AQEAQOpaqueNonJwtSessionTokenValue123456"
DEMO_SF_URL = "https://example-dev-ed.develop.my.salesforce.com"


def _make_config() -> AFCConfig:
    return load_config(
        env_file=None,
        environ={
            "GEMINI_API_KEY": "fake-gemini-key-for-atlas-tests-1234",
            "SALESFORCE_ORG_ALIAS": "demo-calibration-org",
            "SF_INSTANCE_URL": DEMO_SF_URL,
            "SF_AGENT_ID": "0Xx000000000001AAA",
            "SF_CLIENT_ID": "fake-client-id-atlas-tests-5678",
            "SF_CLIENT_SECRET": "fake-client-secret-atlas-tests-9012",
        },
    )


def _mock_response(status_code: int, payload: dict | None = None, text: str = "") -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.headers = {"content-type": "application/json"} if payload is not None else {}
    resp.text = text
    if payload is not None:
        resp.json.return_value = payload
    else:
        resp.json.side_effect = ValueError("no json")
    return resp


class TestAtlasClient(unittest.TestCase):
    def test_authenticate_valid_3_part_jwt_redacted_and_case_insensitive_bearer(self) -> None:
        for token_type in ("Bearer", "bearer", "BEARER"):
            with self.subTest(token_type=token_type):
                http = MagicMock(spec=requests.Session)
                http.post.return_value = _mock_response(
                    200,
                    {
                        "access_token": FAKE_JWT,
                        "token_type": token_type,
                        "scope": "sfap_api chatbot_api api",
                        "instance_url": DEMO_SF_URL,
                    },
                )
                client = AtlasClient(_make_config(), http_session=http)
                self.assertNotIn(FAKE_JWT, client.active_secrets())

                info = client.authenticate()
                self.assertIn(FAKE_JWT, client.active_secrets())
                self.assertEqual(info.http_status, 200)
                self.assertEqual(info.token_type, token_type)
                self.assertEqual(info.jwt_parts, 3)
                self.assertTrue(info.is_jwt)
                self.assertEqual(info.scopes, ["sfap_api", "chatbot_api", "api"])
                self.assertFalse(hasattr(info, "access_token"))
                self.assertNotIn(FAKE_JWT, info.model_dump_json())
                self.assertNotIn(FAKE_JWT, repr(client))

                call_args, call_kwargs = http.post.call_args
                self.assertEqual(call_args[0], f"{DEMO_SF_URL}/services/oauth2/token")
                self.assertEqual(call_kwargs["data"]["grant_type"], "client_credentials")
                self.assertIs(call_kwargs["allow_redirects"], False)

                client.close()
                self.assertNotIn(FAKE_JWT, client.active_secrets())

    def test_authenticate_rejects_opaque_token_with_jwt_diagnostic(self) -> None:
        http = MagicMock(spec=requests.Session)
        http.post.return_value = _mock_response(
            200,
            {"access_token": FAKE_OPAQUE, "token_type": "Bearer", "scope": "sfap_api api"},
        )
        client = AtlasClient(_make_config(), http_session=http)

        with self.assertRaises(AtlasAuthenticationError) as ctx:
            client.authenticate()
        msg = str(ctx.exception)
        self.assertIn("isNamedUserJwtEnabled", msg)
        self.assertNotIn(FAKE_OPAQUE, msg)
        self.assertFalse(client.is_authenticated)

    def test_four_step_protocol_payloads_headers_and_no_redirects(self) -> None:
        http = MagicMock(spec=requests.Session)
        http.post.side_effect = [
            _mock_response(
                200,
                {"access_token": FAKE_JWT, "token_type": "Bearer", "scope": "sfap_api"},
            ),
            _mock_response(
                200,
                {
                    "sessionId": "sess-1234",
                    "messages": [{"type": "Inform", "message": "AFC Calibration Agent initialized."}],
                },
            ),
            _mock_response(
                200,
                {
                    "messages": [
                        {
                            "type": "Inform",
                            "planId": "plan-5678",
                            "message": "I state uncertainty explicitly.",
                        }
                    ]
                },
            ),
        ]
        http.delete.return_value = _mock_response(200, {})

        client = AtlasClient(_make_config(), http_session=http)
        client.authenticate()
        session = client.start_session(external_session_key="ext-key-1")
        reply = client.send_message(session.session_id, "Calibrate uncertainty.", sequence_id=1)
        end_status = client.end_session(session.session_id)

        self.assertEqual(session.session_id, "sess-1234")
        self.assertEqual(session.welcome_message, "AFC Calibration Agent initialized.")
        self.assertEqual(reply.plan_id, "plan-5678")
        self.assertEqual(reply.message_type, "Inform")
        self.assertEqual(reply.text, "I state uncertainty explicitly.")
        self.assertEqual(end_status, 200)

        for call in http.post.call_args_list:
            self.assertIs(call.kwargs["allow_redirects"], False)
        self.assertIs(http.delete.call_args.kwargs["allow_redirects"], False)

        start_url, start_kwargs = http.post.call_args_list[1]
        self.assertEqual(
            start_url[0],
            "https://api.salesforce.com/einstein/ai-agent/v1/agents/0Xx000000000001AAA/sessions",
        )
        self.assertEqual(
            start_kwargs["json"],
            {
                "externalSessionKey": "ext-key-1",
                "instanceConfig": {"endpoint": DEMO_SF_URL},
                "streamingCapabilities": {"chunkTypes": ["Text"]},
                "variables": [],
                "bypassUser": True,
            },
        )
        self.assertEqual(start_kwargs["headers"]["Authorization"], f"Bearer {FAKE_JWT}")

        msg_url, msg_kwargs = http.post.call_args_list[2]
        self.assertEqual(
            msg_url[0],
            "https://api.salesforce.com/einstein/ai-agent/v1/sessions/sess-1234/messages",
        )
        self.assertEqual(
            msg_kwargs["json"],
            {"message": {"sequenceId": 1, "type": "Text", "text": "Calibrate uncertainty."}},
        )

        del_url, del_kwargs = http.delete.call_args
        self.assertEqual(
            del_url[0],
            "https://api.salesforce.com/einstein/ai-agent/v1/sessions/sess-1234",
        )
        self.assertEqual(del_kwargs["headers"]["x-session-end-reason"], "UserRequest")

    def test_session_id_is_url_quoted_in_send_and_end(self) -> None:
        http = MagicMock(spec=requests.Session)
        http.post.side_effect = [
            _mock_response(200, {"access_token": FAKE_JWT, "token_type": "Bearer"}),
            _mock_response(200, {"messages": [{"type": "Inform", "message": "ok"}]}),
        ]
        http.delete.return_value = _mock_response(204, {})

        client = AtlasClient(_make_config(), http_session=http)
        client.authenticate()
        tricky_sid = "sess/../../evil?x=1"
        client.send_message(tricky_sid, "Hello", sequence_id=1)
        client.end_session(tricky_sid)

        expected_quoted = "sess%2F..%2F..%2Fevil%3Fx%3D1"
        self.assertEqual(
            http.post.call_args_list[1].args[0],
            f"https://api.salesforce.com/einstein/ai-agent/v1/sessions/{expected_quoted}/messages",
        )
        self.assertEqual(
            http.delete.call_args.args[0],
            f"https://api.salesforce.com/einstein/ai-agent/v1/sessions/{expected_quoted}",
        )

    def test_redirect_response_is_rejected_without_following(self) -> None:
        http = MagicMock(spec=requests.Session)
        http.post.return_value = _mock_response(302, None, text="Moved Temporarily")
        client = AtlasClient(_make_config(), http_session=http)
        with self.assertRaises(AtlasAuthenticationError) as ctx:
            client.authenticate()
        self.assertIn("HTTP 302", str(ctx.exception))

    def test_safe_error_detail_redacts_before_240_char_truncation(self) -> None:
        cfg = _make_config()
        secret = cfg.sf_client_secret.get_secret_value()
        # Place both a JWT and configured secret straddling the 240-char boundary
        long_prefix = "E" * 225
        body = f"{long_prefix} {FAKE_JWT} and {secret}"
        http = MagicMock(spec=requests.Session)
        http.post.side_effect = [
            _mock_response(200, {"access_token": FAKE_JWT, "token_type": "Bearer"}),
            _mock_response(500, None, text=body),
        ]
        client = AtlasClient(cfg, http_session=http)
        client.authenticate()

        with self.assertRaises(AtlasAPIError) as ctx:
            client.start_session()
        err_text = str(ctx.exception)
        # No partial JWT header fragment (eyJhbGci...) or secret prefix may leak
        self.assertNotIn("eyJhbGci", err_text)
        self.assertNotIn(FAKE_JWT[:12], err_text)
        self.assertNotIn(secret[:10], err_text)
        self.assertIn("[REDACTED", err_text)

    def test_context_manager_tears_down_session_on_error(self) -> None:
        http = MagicMock(spec=requests.Session)
        http.post.side_effect = [
            _mock_response(200, {"access_token": FAKE_JWT, "token_type": "Bearer"}),
            _mock_response(200, {"sessionId": "sess-err-1", "messages": []}),
        ]
        http.delete.return_value = _mock_response(200, {})

        client = AtlasClient(_make_config(), http_session=http)
        with self.assertRaisesRegex(RuntimeError, "simulated turn failure"):
            with client.session() as atlas_session:
                self.assertEqual(atlas_session.session_id, "sess-err-1")
                raise RuntimeError("simulated turn failure")

        http.delete.assert_called_once()
        self.assertEqual(atlas_session.end_http_status, 200)
        self.assertIsNotNone(atlas_session.ended_at_utc)

    def test_exception_messages_redact_bearer_jwt_and_client_secret(self) -> None:
        cfg = _make_config()
        http = MagicMock(spec=requests.Session)
        http.post.side_effect = [
            _mock_response(200, {"access_token": FAKE_JWT, "token_type": "Bearer"}),
            requests.ConnectionError(
                f"Failed header Authorization: Bearer {FAKE_JWT} "
                f"client_secret={cfg.sf_client_secret.get_secret_value()}"
            ),
        ]
        client = AtlasClient(cfg, http_session=http)
        client.authenticate()

        with self.assertRaises(AtlasAPIError) as ctx:
            client.start_session()
        err_text = str(ctx.exception)
        self.assertNotIn(FAKE_JWT, err_text)
        self.assertNotIn(cfg.sf_client_secret.get_secret_value(), err_text)
        self.assertIn("[REDACTED", err_text)


if __name__ == "__main__":
    unittest.main()

"""Offline unit tests for afc_bridge.models redaction helpers."""

from __future__ import annotations

import json
import unittest

from afc_bridge.models import redact_sensitive_text


class TestRedactSensitiveText(unittest.TestCase):
    def test_redacts_unquoted_key_value_secrets(self) -> None:
        raw = (
            "client_secret=super-secret-val&grant_type=client_credentials "
            "api_key:xyz-api-secret access_token=tok123 client_id=cid-999 "
            "refresh_token=rt-888"
        )
        redacted = redact_sensitive_text(raw)

        for secret in ("super-secret-val", "xyz-api-secret", "tok123", "cid-999", "rt-888"):
            self.assertNotIn(secret, redacted)
        self.assertIn("client_secret=[REDACTED]", redacted)
        self.assertIn("grant_type=client_credentials", redacted)
        self.assertIn("api_key:[REDACTED]", redacted)
        self.assertIn("access_token=[REDACTED]", redacted)
        self.assertIn("client_id=[REDACTED]", redacted)
        self.assertIn("refresh_token=[REDACTED]", redacted)

    def test_redacts_json_quoted_key_value_secrets(self) -> None:
        payload = {
            "client_secret": "abc-secret-1",
            "access_token": "tok-secret-2",
            "api_key": "key-secret-3",
            "client_id": "cid-secret-4",
            "refresh_token": "rt-secret-5",
            "status": "ok",
        }
        pretty = json.dumps(payload, indent=2)
        compact = json.dumps(payload, separators=(",", ":"))

        for text in (pretty, compact):
            redacted = redact_sensitive_text(text)
            for secret in (
                "abc-secret-1",
                "tok-secret-2",
                "key-secret-3",
                "cid-secret-4",
                "rt-secret-5",
            ):
                self.assertNotIn(secret, redacted)
            self.assertIn('"status"', redacted)
            self.assertIn('"ok"', redacted)
            parsed = json.loads(redacted)
            self.assertEqual(parsed["client_secret"], "[REDACTED]")
            self.assertEqual(parsed["access_token"], "[REDACTED]")
            self.assertEqual(parsed["api_key"], "[REDACTED]")
            self.assertEqual(parsed["client_id"], "[REDACTED]")
            self.assertEqual(parsed["refresh_token"], "[REDACTED]")

    def test_redacts_bearer_tokens_and_jwts(self) -> None:
        jwt_val = "eyJhbGciOiJSUzI1NiJ9.eyJzY3AiOiJzZmFwX2FwaSJ9.signaturePartXYZ123"
        raw = f"Authorization: Bearer opaqueTokenValue+123/== and token={jwt_val}"
        redacted = redact_sensitive_text(raw)

        self.assertNotIn("opaqueTokenValue", redacted)
        self.assertNotIn(jwt_val, redacted)
        self.assertIn("Bearer [REDACTED]", redacted)
        self.assertIn("[REDACTED_JWT]", redacted)

    def test_redacts_explicit_secret_literals_without_touching_short_strings(self) -> None:
        raw = "error with raw-secret-literal-99 and ok"
        redacted = redact_sensitive_text(raw, secrets=("raw-secret-literal-99", "ok"))
        self.assertNotIn("raw-secret-literal-99", redacted)
        self.assertEqual(redacted, "error with [REDACTED] and ok")


if __name__ == "__main__":
    unittest.main()

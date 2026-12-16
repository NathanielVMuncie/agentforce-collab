"""Offline unit tests for afc_bridge.models redaction helpers."""

from __future__ import annotations

import json
import unittest
from urllib.parse import quote, quote_plus

from afc_bridge.models import redact_sensitive_text


class TestRedactSensitiveText(unittest.TestCase):
    def test_redacts_unquoted_key_value_secrets(self) -> None:
        raw = (
            "client_secret=super-secret-val&grant_type=client_credentials "
            "api_key:xyz-api-secret access_token=tok123 client_id=cid-999 "
            "refresh_token=rt-888 id_token=idt-777 password=pw-secret "
            "x-goog-api-key:goog-hdr-key x-api-key=hdr-key-456"
        )
        redacted = redact_sensitive_text(raw)

        for secret in (
            "super-secret-val",
            "xyz-api-secret",
            "tok123",
            "cid-999",
            "rt-888",
            "idt-777",
            "pw-secret",
            "goog-hdr-key",
            "hdr-key-456",
        ):
            self.assertNotIn(secret, redacted)
        self.assertIn("client_secret=[REDACTED]", redacted)
        self.assertIn("grant_type=client_credentials", redacted)
        self.assertIn("api_key:[REDACTED]", redacted)
        self.assertIn("access_token=[REDACTED]", redacted)
        self.assertIn("client_id=[REDACTED]", redacted)
        self.assertIn("refresh_token=[REDACTED]", redacted)
        self.assertIn("id_token=[REDACTED]", redacted)
        self.assertIn("password=[REDACTED]", redacted)
        self.assertIn("x-goog-api-key:[REDACTED]", redacted)
        self.assertIn("x-api-key=[REDACTED]", redacted)

    def test_redacts_json_quoted_key_value_secrets(self) -> None:
        payload = {
            "client_secret": "abc-secret-1",
            "access_token": "tok-secret-2",
            "api_key": "key-secret-3",
            "client_id": "cid-secret-4",
            "refresh_token": "rt-secret-5",
            "id_token": "id-secret-6",
            "password": "pw-secret-7",
            "authorization": "Basic dXNlcjpwYXNz",
            "x-goog-api-key": "goog-secret-8",
            "x-api-key": "xapi-secret-9",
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
                "id-secret-6",
                "pw-secret-7",
                "dXNlcjpwYXNz",
                "goog-secret-8",
                "xapi-secret-9",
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
            self.assertEqual(parsed["id_token"], "[REDACTED]")
            self.assertEqual(parsed["password"], "[REDACTED]")
            self.assertEqual(parsed["authorization"], "[REDACTED]")
            self.assertEqual(parsed["x-goog-api-key"], "[REDACTED]")
            self.assertEqual(parsed["x-api-key"], "[REDACTED]")

    def test_redacts_bearer_opaque_bang_tokens_and_jwts_with_hyphen_boundaries(self) -> None:
        jwt_val = "eyJhbGciOiJSUzI1NiJ9.eyJzY3AiOiJzZmFwX2FwaSJ9.signaturePartXYZ-"
        sf_opaque = "00D000000000001!AQEAQOpaqueSalesforceSessionToken999"
        raw = (
            f"Authorization: Bearer {sf_opaque} and "
            f"Authorization: Basic dXNlcjpwYXNz and "
            f"jwt={jwt_val} and adjacent_token"
        )
        redacted = redact_sensitive_text(raw)

        self.assertNotIn(sf_opaque, redacted)
        self.assertNotIn("AQEAQOpaque", redacted)
        self.assertNotIn("dXNlcjpwYXNz", redacted)
        self.assertNotIn(jwt_val, redacted)
        self.assertIn("Authorization: Bearer [REDACTED]", redacted)
        self.assertIn("Authorization: Basic [REDACTED]", redacted)
        self.assertIn("[REDACTED_JWT]", redacted)
        # Idempotent on repeated redaction
        self.assertEqual(redact_sensitive_text(redacted), redacted)

    def test_redacts_google_api_key_literals_and_query_key_params(self) -> None:
        fake_google_key = "AIza" + "AbCdEfGhIjKlMnOpQrStUvWxYz012345678"
        raw = (
            f"key literal {fake_google_key} and "
            "https://generativelanguage.googleapis.com/v1/models?key=querySecretKey123&alt=json "
            "and https://example.test/api?foo=1&key=secondSecretKey456#frag"
        )
        redacted = redact_sensitive_text(raw)

        self.assertNotIn(fake_google_key, redacted)
        self.assertNotIn("querySecretKey123", redacted)
        self.assertNotIn("secondSecretKey456", redacted)
        self.assertIn("?key=[REDACTED]&alt=json", redacted)
        self.assertIn("&key=[REDACTED]#frag", redacted)

    def test_redacts_json_escaped_and_url_encoded_configured_secrets(self) -> None:
        secret = 'sec"ret/with\\special+chars&val'
        json_escaped = json.dumps(secret)[1:-1]
        slash_escaped = json_escaped.replace("/", r"\/")
        url_quoted = quote(secret, safe="")
        url_plus = quote_plus(secret)

        raw = (
            f"raw={secret} json={json_escaped} slash={slash_escaped} "
            f"q={url_quoted} qp={url_plus} ok"
        )
        redacted = redact_sensitive_text(raw, secrets=(secret, "ok"))

        for variant in (secret, json_escaped, slash_escaped, url_quoted, url_plus):
            self.assertNotIn(variant, redacted)
        self.assertTrue(redacted.endswith(" ok"))

    def test_redacts_explicit_secret_literals_without_touching_short_strings(self) -> None:
        raw = "error with raw-secret-literal-99 and ok"
        redacted = redact_sensitive_text(raw, secrets=("raw-secret-literal-99", "ok"))
        self.assertNotIn("raw-secret-literal-99", redacted)
        self.assertEqual(redacted, "error with [REDACTED] and ok")


if __name__ == "__main__":
    unittest.main()

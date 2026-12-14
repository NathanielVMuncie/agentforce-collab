"""Offline unit tests for afc_bridge.config."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError

from afc_bridge.config import (
    AUTHORIZED_SF_INSTANCE_HOST,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_REQUEST_TIMEOUT_SECONDS,
    DEFAULT_SF_API_BASE_URL,
    load_config,
)


def _valid_env(**overrides: str) -> dict[str, str]:
    base = {
        "GEMINI_API_KEY": "fake-gemini-key-for-unit-tests-1234",
        "SALESFORCE_ORG_ALIAS": "agentforce-collab",
        "SF_INSTANCE_URL": "https://orgfarm-114b1a0f09-dev-ed.develop.my.salesforce.com/",
        "SF_AGENT_ID": "0XxgK000002i83xSAA",
        "SF_CLIENT_ID": "fake-client-id-for-unit-tests-5678",
        "SF_CLIENT_SECRET": "fake-client-secret-for-unit-tests-9012",
    }
    base.update(overrides)
    return base


class TestAFCConfig(unittest.TestCase):
    def test_valid_config_defaults_and_url_normalization(self) -> None:
        cfg = load_config(env_file=None, environ=_valid_env())
        self.assertEqual(cfg.salesforce_org_alias, "agentforce-collab")
        self.assertEqual(
            cfg.sf_instance_url,
            "https://orgfarm-114b1a0f09-dev-ed.develop.my.salesforce.com",
        )
        self.assertEqual(cfg.sf_agent_id, "0XxgK000002i83xSAA")
        self.assertEqual(cfg.gemini_model, DEFAULT_GEMINI_MODEL)
        self.assertEqual(cfg.sf_api_base_url, DEFAULT_SF_API_BASE_URL)
        self.assertEqual(cfg.request_timeout_seconds, DEFAULT_REQUEST_TIMEOUT_SECONDS)

    def test_dotenv_loaded_and_process_env_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            lines = [f"{k}={v}" for k, v in _valid_env().items()]
            lines.append("GEMINI_MODEL=gemini-4-argon")
            env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            cfg = load_config(
                env_file=env_path,
                environ={"GEMINI_MODEL": "gemini-3.5-flash-lite"},
            )
            self.assertEqual(cfg.gemini_model, "gemini-3.5-flash-lite")

    def test_secret_str_never_leaks_in_repr_str_json_or_summary(self) -> None:
        env = _valid_env()
        cfg = load_config(env_file=None, environ=env)
        exposed = " ".join([repr(cfg), str(cfg), cfg.model_dump_json(), str(cfg.redacted_summary())])
        for secret_key in ("GEMINI_API_KEY", "SF_CLIENT_ID", "SF_CLIENT_SECRET"):
            self.assertNotIn(env[secret_key], exposed)

    def test_rejects_missing_or_placeholder_values(self) -> None:
        for bad_val in ("", "   ", "<gemini_api_key_from_bitwarden>", "CHANGE_ME"):
            with self.subTest(bad_val=bad_val):
                with self.assertRaises(ValidationError):
                    load_config(env_file=None, environ=_valid_env(GEMINI_API_KEY=bad_val))

    def test_rejects_malformed_or_duplicated_url_schemes(self) -> None:
        bad_urls = (
            "https://https://orgfarm-114b1a0f09-dev-ed.develop.my.salesforce.com",
            "http://orgfarm-114b1a0f09-dev-ed.develop.my.salesforce.com",
            "orgfarm-114b1a0f09-dev-ed.develop.my.salesforce.com",
            "https://orgfarm.my.salesforce.com?foo=bar",
        )
        for url in bad_urls:
            with self.subTest(url=url):
                with self.assertRaises(ValidationError):
                    load_config(env_file=None, environ=_valid_env(SF_INSTANCE_URL=url))

    def test_org_isolation_guard_rejects_forbidden_and_other_orgs(self) -> None:
        for alias in ("celeste-dev", "coral-cloud", "CELESTE-DEV", "other-org"):
            with self.subTest(alias=alias):
                with self.assertRaises(ValidationError) as ctx:
                    load_config(env_file=None, environ=_valid_env(SALESFORCE_ORG_ALIAS=alias))
                self.assertIn("Org-isolation", str(ctx.exception))

    def test_org_isolation_guard_rejects_mismatched_sf_instance_host(self) -> None:
        bad_hosts = (
            "https://celeste-dev-ed.develop.my.salesforce.com",
            "https://other-org.my.salesforce.com",
            "https://evil.example.com",
        )
        for url in bad_hosts:
            with self.subTest(url=url):
                with self.assertRaises(ValidationError) as ctx:
                    load_config(env_file=None, environ=_valid_env(SF_INSTANCE_URL=url))
                self.assertIn("Org-isolation", str(ctx.exception))

    def test_rejects_url_userinfo_and_missing_hostname(self) -> None:
        bad_instance_urls = (
            f"https://user:pass@{AUTHORIZED_SF_INSTANCE_HOST}",
            f"https://user@{AUTHORIZED_SF_INSTANCE_HOST}",
            "https://:443",
        )
        for url in bad_instance_urls:
            with self.subTest(field="SF_INSTANCE_URL", url=url):
                with self.assertRaises(ValidationError):
                    load_config(env_file=None, environ=_valid_env(SF_INSTANCE_URL=url))

        with self.subTest(field="SF_API_BASE_URL"):
            with self.assertRaises(ValidationError):
                load_config(
                    env_file=None,
                    environ=_valid_env(SF_API_BASE_URL="https://user:pass@api.salesforce.com"),
                )

    def test_ssrf_guard_rejects_non_salesforce_api_base_url(self) -> None:
        bad_api_urls = (
            "https://evil.example.com",
            "https://127.0.0.1",
            "https://localhost",
            "https://salesforce.com.evil.com",
            "https://not-salesforce.com",
        )
        for url in bad_api_urls:
            with self.subTest(url=url):
                with self.assertRaises(ValidationError):
                    load_config(env_file=None, environ=_valid_env(SF_API_BASE_URL=url))

    def test_accepts_authorized_sf_instance_and_salesforce_api_base_urls(self) -> None:
        for api_base in ("https://api.salesforce.com", "https://salesforce.com"):
            with self.subTest(api_base=api_base):
                cfg = load_config(
                    env_file=None,
                    environ=_valid_env(
                        SF_INSTANCE_URL=f"https://{AUTHORIZED_SF_INSTANCE_HOST}/",
                        SF_API_BASE_URL=api_base,
                    ),
                )
                self.assertEqual(cfg.sf_instance_url, f"https://{AUTHORIZED_SF_INSTANCE_HOST}")
                self.assertEqual(cfg.sf_api_base_url, api_base)

    def test_sf_agent_id_prefix_and_length_validation(self) -> None:
        for bad_id in ("00DgK00000ibHQLUA2", "0Xx123", "0XxgK000002i83xS!A"):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(ValidationError):
                    load_config(env_file=None, environ=_valid_env(SF_AGENT_ID=bad_id))

    def test_deprecated_gemini_models_blocked(self) -> None:
        for bad_model in (
            "gemini-2.5-flash",
            "gemini-2.0-flash",
            "gemini-1.5-pro",
            "models/gemini-2.5-pro",
            "gemini-pro",
        ):
            with self.subTest(bad_model=bad_model):
                with self.assertRaises(ValidationError):
                    load_config(env_file=None, environ=_valid_env(GEMINI_MODEL=bad_model))

        cfg = load_config(env_file=None, environ=_valid_env())
        with self.assertRaises(ValueError):
            cfg.with_model("gemini-2.5-pro")
        upgraded = cfg.with_model("gemini-4-argon")
        self.assertEqual(upgraded.gemini_model, "gemini-4-argon")


if __name__ == "__main__":
    unittest.main()

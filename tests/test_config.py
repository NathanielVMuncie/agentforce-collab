"""Offline unit tests for afc_bridge.config."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError

import afc_bridge
from afc_bridge.config import (
    DEFAULT_ALLOWED_SF_API_HOSTS,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_REQUEST_TIMEOUT_SECONDS,
    DEFAULT_SF_API_BASE_URL,
    load_config,
    validate_gemini_model_name,
)

DEMO_SF_HOST = "example-dev-ed.develop.my.salesforce.com"
DEMO_SF_URL = f"https://{DEMO_SF_HOST}"


def _valid_env(**overrides: str) -> dict[str, str]:
    base = {
        "GEMINI_API_KEY": "fake-gemini-key-for-unit-tests-1234",
        "SALESFORCE_ORG_ALIAS": "demo-calibration-org",
        "SF_INSTANCE_URL": f"{DEMO_SF_URL}/",
        "SF_AGENT_ID": "0Xx000000000001AAA",
        "SF_CLIENT_ID": "fake-client-id-for-unit-tests-5678",
        "SF_CLIENT_SECRET": "fake-client-secret-for-unit-tests-9012",
    }
    base.update(overrides)
    return base


class TestAFCConfig(unittest.TestCase):
    def test_package_all_exports_resolve_cleanly(self) -> None:
        for name in afc_bridge.__all__:
            self.assertTrue(hasattr(afc_bridge, name), f"Missing export in afc_bridge: {name}")
        self.assertFalse(hasattr(afc_bridge, "AUTHORIZED_ORG_ALIAS"))
        self.assertFalse(hasattr(afc_bridge, "FORBIDDEN_ORG_ALIASES"))

    def test_valid_config_defaults_and_url_normalization(self) -> None:
        cfg = load_config(env_file=None, environ=_valid_env())
        self.assertEqual(cfg.salesforce_org_alias, "demo-calibration-org")
        self.assertEqual(cfg.sf_instance_url, DEMO_SF_URL)
        self.assertEqual(cfg.sf_agent_id, "0Xx000000000001AAA")
        self.assertEqual(cfg.gemini_model, DEFAULT_GEMINI_MODEL)
        self.assertEqual(cfg.sf_api_base_url, DEFAULT_SF_API_BASE_URL)
        self.assertEqual(cfg.allowed_sf_api_hosts, DEFAULT_ALLOWED_SF_API_HOSTS)
        self.assertEqual(cfg.request_timeout_seconds, DEFAULT_REQUEST_TIMEOUT_SECONDS)

    def test_accepts_generic_salesforce_subdomains_and_explicit_443_port(self) -> None:
        valid_urls = (
            "https://tenant-a.my.salesforce.com",
            "https://tenant-b.develop.my.salesforce.com/",
            "https://na123.salesforce.com",
            "https://tenant-c.my.salesforce.com:443",
        )
        for url in valid_urls:
            with self.subTest(url=url):
                cfg = load_config(env_file=None, environ=_valid_env(SF_INSTANCE_URL=url))
                self.assertEqual(cfg.sf_instance_url, url.rstrip("/"))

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
        for bad_val in ("", "   ", "<your_gemini_api_key>", "CHANGE_ME"):
            with self.subTest(bad_val=bad_val):
                with self.assertRaises(ValidationError):
                    load_config(env_file=None, environ=_valid_env(GEMINI_API_KEY=bad_val))

    def test_rejects_malformed_ports_paths_and_duplicated_url_schemes(self) -> None:
        bad_urls = (
            f"https://https://{DEMO_SF_HOST}",
            f"http://{DEMO_SF_HOST}",
            DEMO_SF_HOST,
            f"https://{DEMO_SF_HOST}?foo=bar",
            f"https://{DEMO_SF_HOST}#frag",
            f"https://{DEMO_SF_HOST}:8443",
            f"https://{DEMO_SF_HOST}:80",
            f"https://{DEMO_SF_HOST}:99999",
            f"https://{DEMO_SF_HOST}/services/oauth2",
            f"https://{DEMO_SF_HOST}//",
            "https://salesforce.com",
            "https://evil.example.com",
            "https://salesforce.com.evil.com",
            f"https://user:pass@{DEMO_SF_HOST}",
            f"https://user@{DEMO_SF_HOST}",
            "https://:443",
        )
        for url in bad_urls:
            with self.subTest(url=url):
                with self.assertRaises(ValidationError):
                    load_config(env_file=None, environ=_valid_env(SF_INSTANCE_URL=url))

    def test_optional_env_driven_org_alias_and_host_policies(self) -> None:
        # Allowlist accepts matching alias (case-insensitive) and rejects others
        cfg = load_config(
            env_file=None,
            environ=_valid_env(
                SALESFORCE_ORG_ALIAS="My-Sandbox",
                AFC_ALLOWED_ORG_ALIASES="my-sandbox, staging-org",
            ),
        )
        self.assertEqual(cfg.salesforce_org_alias, "My-Sandbox")
        self.assertEqual(cfg.allowed_org_aliases, ("my-sandbox", "staging-org"))
        self.assertIn("AFC_ALLOWED_ORG_ALIASES", cfg.redacted_summary())

        with self.assertRaises(ValidationError) as ctx:
            load_config(
                env_file=None,
                environ=_valid_env(
                    SALESFORCE_ORG_ALIAS="other-org",
                    AFC_ALLOWED_ORG_ALIASES="my-sandbox",
                ),
            )
        self.assertIn("Org-isolation", str(ctx.exception))

        # Blocklist rejects matching alias even if present in allowlist (fail-closed)
        with self.assertRaises(ValidationError) as ctx2:
            load_config(
                env_file=None,
                environ=_valid_env(
                    SALESFORCE_ORG_ALIAS="blocked-org",
                    AFC_ALLOWED_ORG_ALIASES="blocked-org",
                    AFC_FORBIDDEN_ORG_ALIASES="BLOCKED-ORG, prod-org",
                ),
            )
        self.assertIn("Org-isolation", str(ctx2.exception))

        # Host allowlist pins SF_INSTANCE_URL hostname
        cfg_host = load_config(
            env_file=None,
            environ=_valid_env(
                AFC_ALLOWED_SF_HOSTS=f"{DEMO_SF_HOST}, alt.my.salesforce.com",
            ),
        )
        self.assertEqual(cfg_host.sf_instance_url, DEMO_SF_URL)

        with self.assertRaises(ValidationError) as ctx3:
            load_config(
                env_file=None,
                environ=_valid_env(
                    SF_INSTANCE_URL="https://unlisted.my.salesforce.com",
                    AFC_ALLOWED_SF_HOSTS=DEMO_SF_HOST,
                ),
            )
        self.assertIn("Org-isolation", str(ctx3.exception))

        # Non-Salesforce host in AFC_ALLOWED_SF_HOSTS is rejected
        with self.assertRaises(ValidationError):
            load_config(
                env_file=None,
                environ=_valid_env(AFC_ALLOWED_SF_HOSTS="evil.example.com"),
            )

    def test_sf_api_base_url_strict_gateway_allowlist_and_override(self) -> None:
        bad_api_urls = (
            "https://evil.example.com",
            "https://127.0.0.1",
            "https://localhost",
            "https://salesforce.com.evil.com",
            "https://not-salesforce.com",
            "https://salesforce.com",
            "https://other.salesforce.com",
            "https://user:pass@api.salesforce.com",
            "https://api.salesforce.com:8443",
            "https://api.salesforce.com/custom/path",
        )
        for url in bad_api_urls:
            with self.subTest(url=url):
                with self.assertRaises(ValidationError):
                    load_config(env_file=None, environ=_valid_env(SF_API_BASE_URL=url))

        # Explicit AFC_ALLOWED_SF_API_HOSTS override permits valid Salesforce API subdomains
        cfg = load_config(
            env_file=None,
            environ=_valid_env(
                SF_API_BASE_URL="https://test-api.salesforce.com/",
                AFC_ALLOWED_SF_API_HOSTS="api.salesforce.com, test-api.salesforce.com",
            ),
        )
        self.assertEqual(cfg.sf_api_base_url, "https://test-api.salesforce.com")

        # Override still blocks non-Salesforce hosts
        with self.assertRaises(ValidationError):
            load_config(
                env_file=None,
                environ=_valid_env(
                    SF_API_BASE_URL="https://evil.example.com",
                    AFC_ALLOWED_SF_API_HOSTS="evil.example.com",
                ),
            )

    def test_sf_agent_id_prefix_and_length_validation(self) -> None:
        for bad_id in ("00D000000000001AAA", "0Xx123", "0Xx000000000001!AA"):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(ValidationError):
                    load_config(env_file=None, environ=_valid_env(SF_AGENT_ID=bad_id))

    def test_gemini_model_strict_allowlist(self) -> None:
        for good_model in (
            "gemini-4-hydrogen",
            "gemini-4-argon",
            "gemini-3.5-flash-lite",
            "models/gemini-4-hydrogen",
            "gemini-4.5-pro",
            "gemini-5-ultra",
        ):
            with self.subTest(good_model=good_model):
                self.assertEqual(validate_gemini_model_name(good_model), good_model)

        for bad_model in (
            "gemini-2.5-flash",
            "gemini-2.0-flash",
            "gemini-1.5-pro",
            "models/gemini-2.5-pro",
            "gemini-3.0-pro",
            "gemini-pro",
            "gemini-flash-latest",
            "publishers/google/models/gemini-4-hydrogen",
            "gemini-4 hydrogen",
            " gemini-4-hydrogen",
            "gemini-4-hydrogen\n",
            "gemini-4-hydrogen\x00",
            "GEMINI-4-HYDROGEN",
        ):
            with self.subTest(bad_model=bad_model):
                with self.assertRaises(ValueError):
                    validate_gemini_model_name(bad_model)

        cfg = load_config(env_file=None, environ=_valid_env())
        with self.assertRaises(ValueError):
            cfg.with_model("gemini-2.5-pro")
        with self.assertRaises(ValueError):
            cfg.with_model("gemini-3.0-flash")
        upgraded = cfg.with_model("gemini-4-argon")
        self.assertEqual(upgraded.gemini_model, "gemini-4-argon")


if __name__ == "__main__":
    unittest.main()

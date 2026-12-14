"""Offline unit tests for afc_bridge.probe CLI."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rich.console import Console

from afc_bridge.probe import build_parser, main


def _write_temp_env(directory: str) -> tuple[Path, dict[str, str]]:
    values = {
        "GEMINI_API_KEY": "fake-gemini-cli-secret-1111",
        "SALESFORCE_ORG_ALIAS": "agentforce-collab",
        "SF_INSTANCE_URL": "https://orgfarm-114b1a0f09-dev-ed.develop.my.salesforce.com",
        "SF_AGENT_ID": "0XxgK000002i83xSAA",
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
            self.assertIn("agentforce-collab", output)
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
            self.assertIn("Deprecated Gemini model", output)
            for key in ("GEMINI_API_KEY", "SF_CLIENT_ID", "SF_CLIENT_SECRET"):
                self.assertNotIn(values[key], output)

    def test_rejects_non_positive_turns(self) -> None:
        buf = io.StringIO()
        console = Console(file=buf, force_terminal=False, color_system=None)
        rc = main(["--mode", "check-config", "--turns", "0"], console=console)
        self.assertEqual(rc, 1)
        self.assertIn("--turns", buf.getvalue())


if __name__ == "__main__":
    unittest.main()

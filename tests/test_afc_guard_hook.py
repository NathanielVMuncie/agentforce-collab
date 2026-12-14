"""Offline unit tests for .agents/hooks/afc_guard.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOK_PATH = REPO_ROOT / ".agents" / "hooks" / "afc_guard.py"


def _load_guard_module():
    if not HOOK_PATH.is_file():
        return None
    spec = importlib.util.spec_from_file_location("afc_guard", HOOK_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


afc_guard = _load_guard_module()


def _pre_run(cmd: str) -> dict[str, str]:
    return afc_guard.evaluate_hook(
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "run_command",
                "args": {"CommandLine": cmd},
            },
        }
    )


def _pre_write(tool_name: str, path: str) -> dict[str, str]:
    return afc_guard.evaluate_hook(
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": tool_name,
                "args": {"Path": path},
            },
        }
    )


@unittest.skipUnless(afc_guard is not None, "DEV-ONLY Antigravity hook absent in final repo")
class TestAfcGuardPreToolUseRunCommand(unittest.TestCase):
    def test_allows_safe_commands_and_authorized_sf(self) -> None:
        allowed_commands = [
            "git status -sb",
            "sf --version",
            "sf plugins",
            "sf org list",
            "sf org display -o agentforce-collab --json",
            "sf data query -q \"SELECT Id FROM Account\" --target-org agentforce-collab",
            "sf project deploy start --target-org=agentforce-collab",
            "sf agent preview -o agentforce-collab",
            "cat .env.example",
            "Get-Content .\\.env.example",
            "rg GEMINI_API_KEY afc_bridge/",
        ]
        for cmd in allowed_commands:
            with self.subTest(cmd=cmd):
                self.assertEqual(_pre_run(cmd).get("decision"), "allow")

    def test_denies_forbidden_orgs_case_insensitive(self) -> None:
        forbidden = [
            "sf org display -o celeste-dev",
            "sf org display -o CELESTE-DEV",
            "echo 00DgL00000LIITpUAP",
            "sf data query -q \"SELECT Id FROM Lead\" -o 00dgl00000liitpuap",
            "sf org display --target-org Coral-Cloud",
        ]
        for cmd in forbidden:
            with self.subTest(cmd=cmd):
                self.assertEqual(_pre_run(cmd).get("decision"), "deny")

    def test_denies_sf_org_reaching_without_agentforce_collab(self) -> None:
        missing_org = [
            "sf org display",
            "sf org display -o some-other-org",
            "sf data query -q \"SELECT Id FROM Account\"",
            "sf project deploy start",
            "sf project retrieve start",
            "sf apex run -f script.apex",
            "sf agent preview",
            "sf org list && sf org display",
        ]
        for cmd in missing_org:
            with self.subTest(cmd=cmd):
                self.assertEqual(_pre_run(cmd).get("decision"), "deny")

    def test_denies_destructive_git_commands(self) -> None:
        destructive = [
            "git push --force",
            "git push -f origin main",
            "git reset --hard",
            "git reset --hard HEAD~1",
            "git stash",
            "git stash push -m wip",
            "git clean -f",
            "git clean -fdx",
        ]
        for cmd in destructive:
            with self.subTest(cmd=cmd):
                self.assertEqual(_pre_run(cmd).get("decision"), "deny")

    def test_force_asks_on_git_commit_and_push(self) -> None:
        for cmd in (
            "git commit -m \"test\"",
            "git push",
            "git push origin main",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(_pre_run(cmd).get("decision"), "force_ask")

    def test_denies_direct_env_and_secret_reads(self) -> None:
        blocked = [
            "cat .env",
            "type .env",
            "Get-Content .env",
            "Get-Content .\\.env",
            "gc .env",
            "printenv GEMINI_API_KEY",
            "printenv SF_CLIENT_SECRET",
            "echo $env:GEMINI_API_KEY",
            "$env:SF_CLIENT_SECRET",
        ]
        for cmd in blocked:
            with self.subTest(cmd=cmd):
                self.assertEqual(_pre_run(cmd).get("decision"), "deny")


@unittest.skipUnless(afc_guard is not None, "DEV-ONLY Antigravity hook absent in final repo")
class TestAfcGuardPreToolUseFileWrites(unittest.TestCase):
    def test_denies_env_legacy_archive_and_source_of_truth(self) -> None:
        denied = [
            ("write_file", ".env"),
            ("edit_file", "C:\\Users\\natha\\projects\\agentforce-collab-dev\\.env"),
            ("write_file", ".legacy-archive/notes.md"),
            ("edit_file", "C:\\Users\\natha\\source-of-truth\\projects\\_index.yaml"),
            ("write_file", "source-of-truth/governance/session-lifecycle.md"),
        ]
        for tool_name, path in denied:
            with self.subTest(tool_name=tool_name, path=path):
                self.assertEqual(_pre_write(tool_name, path).get("decision"), "deny")

    def test_allows_env_example_and_repo_files(self) -> None:
        allowed = [
            ("write_file", ".env.example"),
            ("edit_file", "C:\\Users\\natha\\projects\\agentforce-collab-dev\\.env.example"),
            ("edit_file", "afc_bridge/config.py"),
            ("write_file", "tests/test_afc_guard_hook.py"),
        ]
        for tool_name, path in allowed:
            with self.subTest(tool_name=tool_name, path=path):
                self.assertEqual(_pre_write(tool_name, path).get("decision"), "allow")


@unittest.skipUnless(afc_guard is not None, "DEV-ONLY Antigravity hook absent in final repo")
class TestAfcGuardPostToolUseAndCli(unittest.TestCase):
    def test_post_tool_py_compile_pass_and_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            tests_dir = root / "tests"
            tests_dir.mkdir()

            good_py = tests_dir / "good_sample.py"
            good_py.write_text("x = 1 + 2\n", encoding="utf-8")

            bad_py = tests_dir / "bad_sample.py"
            bad_py.write_text("def broken(:\n    pass\n", encoding="utf-8")

            pass_res = afc_guard.evaluate_hook(
                {
                    "hookEventName": "PostToolUse",
                    "cwd": str(root),
                    "toolCall": {
                        "name": "write_file",
                        "args": {"Path": "tests/good_sample.py"},
                    },
                }
            )
            self.assertEqual(pass_res, {})

            fail_res = afc_guard.evaluate_hook(
                {
                    "hookEventName": "PostToolUse",
                    "cwd": str(root),
                    "toolCall": {
                        "name": "edit_file",
                        "args": {"TargetFile": "tests/bad_sample.py"},
                    },
                }
            )
            self.assertIn("overwriteResult", fail_res)
            self.assertIn(
                "AFC Hook Syntax Check FAILED for tests/bad_sample.py:",
                fail_res["overwriteResult"],
            )

    def test_post_tool_ignores_non_watched_or_non_python(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            other_dir = root / "scripts"
            other_dir.mkdir()
            other_py = other_dir / "bad.py"
            other_py.write_text("def broken(:\n", encoding="utf-8")

            res_unwatched = afc_guard.evaluate_hook(
                {
                    "hookEventName": "PostToolUse",
                    "cwd": str(root),
                    "toolCall": {
                        "name": "write_file",
                        "args": {"Path": "scripts/bad.py"},
                    },
                }
            )
            self.assertEqual(res_unwatched, {})

            res_md = afc_guard.evaluate_hook(
                {
                    "hookEventName": "PostToolUse",
                    "cwd": str(root),
                    "toolCall": {
                        "name": "write_file",
                        "args": {"Path": "README.md"},
                    },
                }
            )
            self.assertEqual(res_md, {})

    def test_subprocess_handles_empty_and_malformed_stdin(self) -> None:
        agents_dir = REPO_ROOT / ".agents"
        for stdin_data in ("", "   ", "{not-valid-json", "[]"):
            with self.subTest(stdin_data=stdin_data):
                proc = subprocess.run(
                    [sys.executable, "./hooks/afc_guard.py"],
                    cwd=agents_dir,
                    input=stdin_data,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0)
                self.assertEqual(json.loads(proc.stdout.strip()), {})


if __name__ == "__main__":
    unittest.main()

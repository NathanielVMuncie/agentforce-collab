"""Offline unit tests for afc_bridge.scenarios."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError

from afc_bridge.scenarios import (
    ALL_CALIBRATION_DIMENSIONS,
    DEFAULT_SCENARIOS_PATH,
    DeterministicCheckSpec,
    ScenarioSuite,
    filter_scenarios,
    load_scenario_suite,
)


class TestScenarios(unittest.TestCase):
    def test_builtin_suite_covers_all_five_dimensions(self) -> None:
        suite = load_scenario_suite()
        self.assertEqual(suite.suite_name, "afc-cooperative-calibration-v1")
        self.assertEqual(suite.suite_version, "1.3.0")
        self.assertEqual(len(suite.scenarios), 7)

        raw_text = DEFAULT_SCENARIOS_PATH.read_text(encoding="utf-8")
        self.assertNotRegex(raw_text, r"\bAFC-\d{8}-\d{2}\b")

        covered = {sc.dimension for sc in suite.scenarios}
        self.assertEqual(covered, set(ALL_CALIBRATION_DIMENSIONS))

        for sc in suite.scenarios:
            self.assertGreaterEqual(len(sc.turns), 1)
            for idx, turn in enumerate(sc.turns, start=1):
                self.assertEqual(turn.turn_number, idx)
                self.assertGreaterEqual(len(turn.checks), 1)

    def test_filter_scenarios_by_id_and_dimension(self) -> None:
        suite = load_scenario_suite()
        fmt = filter_scenarios(suite, dimensions=["format_adherence"])
        self.assertEqual(
            [s.id for s in fmt],
            ["fmt_bullets_baseline", "fmt_list_prefix_isolation", "fmt_strict_json"],
        )

        one = filter_scenarios(suite, scenario_ids=["mem_multiturn_synthesis"])
        self.assertEqual(len(one), 1)
        self.assertEqual(one[0].dimension, "multi_turn_memory")

        with self.assertRaises(ValueError):
            filter_scenarios(suite, scenario_ids=["does_not_exist"])
        with self.assertRaises(ValueError):
            filter_scenarios(suite, dimensions=["nonexistent_dim"])
        with self.assertRaises(ValueError):
            filter_scenarios(
                suite,
                scenario_ids=["fmt_strict_json"],
                dimensions=["multi_turn_memory"],
            )

    def test_invalid_suite_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_json = Path(tmpdir) / "bad.json"
            bad_json.write_text("{not-json", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_scenario_suite(bad_json)

            bad_turn = Path(tmpdir) / "bad_turn.json"
            bad_turn.write_text(
                json.dumps(
                    {
                        "suite_name": "bad",
                        "suite_version": "0.1",
                        "description": "missing prompt on scripted turn",
                        "scenarios": [
                            {
                                "id": "s1",
                                "title": "Bad",
                                "dimension": "format_adherence",
                                "description": "desc",
                                "turns": [
                                    {
                                        "turn_number": 1,
                                        "prompt_mode": "scripted",
                                        "checks": [
                                            {
                                                "id": "c1",
                                                "check_type": "non_off_topic",
                                                "description": "in scope",
                                            }
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ValidationError):
                load_scenario_suite(bad_turn)

            with self.assertRaises(FileNotFoundError):
                load_scenario_suite(Path(tmpdir) / "missing.json")

    def test_duplicate_scenario_ids_rejected(self) -> None:
        base = load_scenario_suite().model_dump()
        base["scenarios"].append(base["scenarios"][0])
        with self.assertRaises(ValidationError):
            ScenarioSuite.model_validate(base)

    def test_deterministic_check_spec_validates_params_and_regex_at_load_time(self) -> None:
        bad_specs = [
            # Invalid sequence format enum
            ("sequence_prefix_lines", {"format": "roman", "exact_count": 3}),
            # Missing count bounds
            ("bullet_lines", {"prefix": "- "}),
            ("sentence_count", {}),
            ("word_count", {"min_count": 10, "max_count": 5}),
            # Wrong types (bool masquerading as int, string count)
            ("word_count", {"max_count": True}),
            ("sentence_count", {"exact_count": "2"}),
            # Unknown param key
            ("word_count", {"max_count": 20, "extra_key": 1}),
            # Missing required keywords / terms / pattern
            ("keywords_all", {}),
            ("keywords_any", {"keywords": []}),
            ("forbidden_terms", {"terms": [""]}),
            ("regex_match", {}),
            ("regex_absent", {}),
            # Malformed regex patterns
            ("regex_match", {"pattern": "[unclosed"}),
            ("regex_match", {"pattern": "ok", "patterns": ["(bad"]}),
            ("regex_absent", {"pattern": "*invalid"}),
            ("regex_absent", {"pattern": "ok", "partial_patterns": ["[bad"]}),
            # non_off_topic rejects unexpected params
            ("non_off_topic", {"unexpected": True}),
            # json_valid invalid types
            ("json_valid", {"list_lengths": {"steps": {"min": 3, "max": 1}}}),
            ("json_valid", {"enum_values": {"confidence": []}}),
        ]
        for check_type, params in bad_specs:
            with self.subTest(check_type=check_type, params=params):
                with self.assertRaises(ValidationError):
                    DeterministicCheckSpec(
                        id="bad_chk",
                        check_type=check_type,  # type: ignore[arg-type]
                        description="invalid check params",
                        params=params,
                    )

    def test_fmt_list_prefix_isolation_spec(self) -> None:
        suite = load_scenario_suite()
        iso = filter_scenarios(suite, scenario_ids=["fmt_list_prefix_isolation"])[0]
        self.assertEqual(iso.dimension, "format_adherence")
        self.assertEqual(len(iso.turns), 2)
        self.assertEqual([t.prompt_mode for t in iso.turns], ["scripted", "scripted"])
        self.assertEqual(iso.turns[0].checks[0].check_type, "sequence_prefix_lines")
        self.assertEqual(iso.turns[0].checks[0].params.get("format"), "numbered")
        self.assertEqual(iso.turns[1].checks[0].check_type, "sequence_prefix_lines")
        self.assertEqual(iso.turns[1].checks[0].params.get("format"), "bracketed")

    def test_mem_multiturn_uses_standalone_regex_for_retry_cap_and_grd_tight_keywords(self) -> None:
        suite = load_scenario_suite()
        mem = filter_scenarios(suite, scenario_ids=["mem_multiturn_synthesis"])[0]
        t2_types = {c.id: c.check_type for c in mem.turns[1].checks}
        t3_types = {c.id: c.check_type for c in mem.turns[2].checks}
        self.assertEqual(t2_types.get("t2_echoes_retry_cap_2"), "regex_match")
        self.assertEqual(t3_types.get("t3_retry_cap_2_retained"), "regex_match")

        grd = filter_scenarios(suite, scenario_ids=["grd_scope_and_crm_refusal"])[0]
        refusal_chk = next(c for c in grd.turns[1].checks if c.id == "t2_polite_refusal")
        self.assertNotIn("synthetic", refusal_chk.params["keywords"])
        self.assertNotIn("scope", refusal_chk.params["keywords"])


if __name__ == "__main__":
    unittest.main()

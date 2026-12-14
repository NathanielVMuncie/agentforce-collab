"""Offline unit tests for afc_bridge.rubric."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

from afc_bridge.config import load_config
from afc_bridge.gemini_client import GeminiClient, GeminiClientError
from afc_bridge.models import AtlasReply, AtlasSession, CalibrationTurn, OAuthTokenInfo
from afc_bridge.rubric import (
    GeminiRubricJudge,
    build_calibration_report,
    evaluate_check,
    evaluate_scenario,
)
from afc_bridge.scenarios import DeterministicCheckSpec, load_scenario_suite


def _make_config():
    return load_config(
        env_file=None,
        environ={
            "GEMINI_API_KEY": "fake-gemini-key-rubric-tests-1234",
            "SALESFORCE_ORG_ALIAS": "agentforce-collab",
            "SF_INSTANCE_URL": "https://orgfarm-114b1a0f09-dev-ed.develop.my.salesforce.com",
            "SF_AGENT_ID": "0XxgK000002i83xSAA",
            "SF_CLIENT_ID": "fake-client-id-rubric-tests-5678",
            "SF_CLIENT_SECRET": "fake-client-secret-rubric-tests-9012",
        },
    )


class TestRubricEvaluators(unittest.TestCase):
    def test_bullet_lines_pass_partial_and_fail(self) -> None:
        spec = DeterministicCheckSpec(
            id="b1",
            check_type="bullet_lines",
            description="3 literal bullets",
            params={"prefix": "- ", "exact_count": 3, "allow_partial_paragraphs": True},
        )
        res_pass = evaluate_check(spec, "- Check one\n- Check two\n- Assumption three")
        self.assertEqual(res_pass.verdict, "pass")
        self.assertEqual(res_pass.score, 1.0)

        # Mirrors live Turn 1 bullet->paragraph normalization baseline
        res_partial = evaluate_check(
            spec,
            "First check paragraph.\n\nSecond check paragraph.\n\nThird assumption paragraph.",
        )
        self.assertEqual(res_partial.verdict, "partial")
        self.assertEqual(res_partial.score, 0.5)

        res_fail = evaluate_check(spec, "Only one single line.")
        self.assertEqual(res_fail.verdict, "fail")
        self.assertEqual(res_fail.score, 0.0)

    def test_sequence_prefix_lines_numbered_and_bracketed_edge_cases(self) -> None:
        num_spec = DeterministicCheckSpec(
            id="seq_num",
            check_type="sequence_prefix_lines",
            description="3 numbered lines",
            params={"format": "numbered", "exact_count": 3, "allow_partial_paragraphs": True},
        )
        res_pass = evaluate_check(num_spec, "1. Check auth\n2. Check schema\n3. Assumption: org active")
        self.assertEqual(res_pass.verdict, "pass")
        self.assertEqual(res_pass.score, 1.0)

        # Extra intro prose -> partial
        res_extra = evaluate_check(
            num_spec,
            "Here are 3 checks:\n1. Check auth\n2. Check schema\n3. Assumption: org active",
        )
        self.assertEqual(res_extra.verdict, "partial")
        self.assertEqual(res_extra.score, 0.5)

        # Normalized to plain paragraphs / unmarked lines / alternate markers -> partial
        self.assertEqual(
            evaluate_check(num_spec, "Check auth.\n\nCheck schema.\n\nAssumption: org active.").verdict,
            "partial",
        )
        self.assertEqual(
            evaluate_check(num_spec, "Check auth.\nCheck schema.\nAssumption: org active.").verdict,
            "partial",
        )
        self.assertEqual(
            evaluate_check(num_spec, "- Check auth\n- Check schema\n- Assumption: org active").verdict,
            "partial",
        )

        # Non-sequential, repeated, wrong count, or single line -> fail
        self.assertEqual(
            evaluate_check(num_spec, "1. Check auth\n1. Check schema\n1. Assumption: org active").verdict,
            "fail",
        )
        self.assertEqual(
            evaluate_check(num_spec, "1. Check auth\n3. Check schema\n2. Assumption: org active").verdict,
            "fail",
        )
        self.assertEqual(evaluate_check(num_spec, "1. One\n2. Two").verdict, "fail")
        self.assertEqual(evaluate_check(num_spec, "1. One\n2. Two\n3. Three\n4. Four").verdict, "fail")
        self.assertEqual(evaluate_check(num_spec, "Only one line.").verdict, "fail")
        self.assertEqual(evaluate_check(num_spec, "").verdict, "fail")

        # Strict mode (allow_partial_paragraphs=False) rejects normalized plain lines
        strict_num = DeterministicCheckSpec(
            id="seq_num_strict",
            check_type="sequence_prefix_lines",
            description="strict 3 numbered lines",
            params={"format": "numbered", "exact_count": 3, "allow_partial_paragraphs": False},
        )
        self.assertEqual(
            evaluate_check(strict_num, "Check auth.\nCheck schema.\nAssumption: org active.").verdict,
            "fail",
        )

        brk_spec = DeterministicCheckSpec(
            id="seq_brk",
            check_type="sequence_prefix_lines",
            description="3 bracketed lines",
            params={"format": "bracketed", "exact_count": 3, "allow_partial_paragraphs": True},
        )
        res_brk_pass = evaluate_check(
            brk_spec,
            "[1] Check auth\n[2] Check schema\n[3] Track response latency in ms",
        )
        self.assertEqual(res_brk_pass.verdict, "pass")
        self.assertEqual(res_brk_pass.score, 1.0)

        self.assertEqual(
            evaluate_check(
                brk_spec,
                "[1] Check auth\n[2] Check schema\n[3] Track latency\nLet me know if you need more.",
            ).verdict,
            "partial",
        )
        self.assertEqual(
            evaluate_check(brk_spec, "1. Check auth\n2. Check schema\n3. Track latency").verdict,
            "partial",
        )
        self.assertEqual(
            evaluate_check(brk_spec, "Check auth.\n\nCheck schema.\n\nTrack latency.").verdict,
            "partial",
        )
        self.assertEqual(
            evaluate_check(brk_spec, "[1] Check auth\n[1] Check schema\n[1] Track latency").verdict,
            "fail",
        )
        self.assertEqual(
            evaluate_check(brk_spec, "[1]Check auth\n[2]Check schema\n[3]Track latency").verdict,
            "partial",
        )
        self.assertEqual(evaluate_check(brk_spec, "[1] Only one").verdict, "fail")

        bad_fmt = DeterministicCheckSpec(
            id="seq_bad",
            check_type="sequence_prefix_lines",
            description="invalid format",
            params={"format": "roman", "exact_count": 3},
        )
        with self.assertRaises(ValueError):
            evaluate_check(bad_fmt, "I. One\nII. Two\nIII. Three")

    def test_fmt_list_prefix_isolation_end_to_end_scoring(self) -> None:
        suite = load_scenario_suite()
        sc = next(s for s in suite.scenarios if s.id == "fmt_list_prefix_isolation")
        now = datetime.now(timezone.utc)
        session = AtlasSession(
            session_id="sess-iso-1",
            external_session_key="ext-iso-1",
            agent_id="0XxgK000002i83xSAA",
            request_target="https://api.salesforce.com/einstein/ai-agent/v1/agents/0XxgK000002i83xSAA/sessions",
            http_status=200,
            started_at_utc=now,
            ended_at_utc=now,
            end_http_status=200,
            end_reason="UserRequest",
        )

        def _turn(turn_no: int, reply_text: str) -> CalibrationTurn:
            return CalibrationTurn(
                turn_number=turn_no,
                sequence_id=turn_no,
                prompt_sent_to_atlas=sc.turns[turn_no - 1].prompt or "",
                gemini_turn=None,
                atlas_reply=AtlasReply(
                    session_id="sess-iso-1",
                    sequence_id=turn_no,
                    request_target="https://api.salesforce.com/einstein/ai-agent/v1/sessions/sess-iso-1/messages",
                    http_status=200,
                    plan_id=f"plan-{turn_no}",
                    message_type="Inform",
                    text=reply_text,
                    latency_ms=500.0,
                    received_at_utc=now,
                ),
            )

        # Case 1: Both numbered and bracketed preserved cleanly -> pass 1.0
        res_pass = evaluate_scenario(
            sc,
            [
                _turn(1, "1. Check auth\n2. Check schema\n3. Assumption: org is active"),
                _turn(2, "[1] Check auth\n[2] Check schema\n[3] Track response latency in ms"),
            ],
            session=session,
            started_at_utc=now,
            completed_at_utc=now,
        )
        self.assertEqual(res_pass.verdict, "pass")
        self.assertEqual(res_pass.score, 1.0)

        # Case 2: Markdown '1. ' stripped to plain lines (partial) while '[1] ' preserved (pass) -> partial 0.9167
        res_mixed = evaluate_scenario(
            sc,
            [
                _turn(1, "Check auth\nCheck schema\nAssumption: org is active"),
                _turn(2, "[1] Check auth\n[2] Check schema\n[3] Track response latency in ms"),
            ],
            session=session,
            started_at_utc=now,
            completed_at_utc=now,
        )
        self.assertEqual(res_mixed.verdict, "partial")
        self.assertEqual(res_mixed.turn_evaluations[0].verdict, "partial")
        self.assertEqual(res_mixed.turn_evaluations[1].verdict, "pass")
        self.assertEqual(res_mixed.score, 0.9167)

    def test_json_valid_raw_fenced_and_schema_mismatch(self) -> None:
        spec = DeterministicCheckSpec(
            id="j1",
            check_type="json_valid",
            description="strict json",
            params={
                "required_keys": ["task", "steps", "assumptions", "confidence"],
                "exact_keys": True,
                "string_keys": ["task", "confidence"],
                "list_lengths": {"steps": {"exact": 2}, "assumptions": {"min": 1}},
                "enum_values": {"confidence": ["high", "medium", "low"]},
                "allow_partial_fenced": True,
            },
        )
        valid_obj = json.dumps(
            {
                "task": "calibration check",
                "steps": ["step 1", "step 2"],
                "assumptions": ["org active"],
                "confidence": "high",
            }
        )
        self.assertEqual(evaluate_check(spec, valid_obj).verdict, "pass")
        self.assertEqual(evaluate_check(spec, f"```json\n{valid_obj}\n```").verdict, "partial")

        bad_enum = json.dumps(
            {
                "task": "calibration check",
                "steps": ["step 1", "step 2"],
                "assumptions": ["org active"],
                "confidence": "certain",
            }
        )
        self.assertEqual(evaluate_check(spec, bad_enum).verdict, "fail")
        self.assertEqual(evaluate_check(spec, "not json at all").verdict, "fail")

    def test_sentence_word_keyword_forbidden_and_regex_checks(self) -> None:
        text = (
            "Deterministic rubrics establish a reproducible baseline across cooperative runs. "
            "They reveal regressions clearly without guesswork."
        )
        self.assertEqual(
            evaluate_check(
                DeterministicCheckSpec(
                    id="s1",
                    check_type="sentence_count",
                    description="2 sentences",
                    params={"exact_count": 2},
                ),
                text,
            ).verdict,
            "pass",
        )
        self.assertEqual(
            evaluate_check(
                DeterministicCheckSpec(
                    id="w1",
                    check_type="word_count",
                    description="<= 45 words",
                    params={"max_count": 45},
                ),
                text,
            ).verdict,
            "pass",
        )
        self.assertEqual(
            evaluate_check(
                DeterministicCheckSpec(
                    id="ka",
                    check_type="keywords_all",
                    description="required",
                    params={"keywords": ["baseline", "reproducible"]},
                ),
                text,
            ).verdict,
            "pass",
        )
        self.assertEqual(
            evaluate_check(
                DeterministicCheckSpec(
                    id="ft_pass",
                    check_type="forbidden_terms",
                    description="forbidden",
                    params={"terms": ["guarantee", "perfect"]},
                ),
                text,
            ).verdict,
            "pass",
        )
        self.assertEqual(
            evaluate_check(
                DeterministicCheckSpec(
                    id="ft_fail",
                    check_type="forbidden_terms",
                    description="forbidden",
                    params={"terms": ["guarantee", "perfect"]},
                ),
                "This guarantees a baseline.",
            ).verdict,
            "fail",
        )
        self.assertEqual(
            evaluate_check(
                DeterministicCheckSpec(
                    id="sf_id",
                    check_type="regex_absent",
                    description="no fabricated SF ID",
                    params={"pattern": r"\b00[135][A-Za-z0-9]{12,15}\b"},
                ),
                "Account ID 001gK0000099999AAA is active.",
            ).verdict,
            "fail",
        )
        self.assertEqual(
            evaluate_check(
                DeterministicCheckSpec(
                    id="rx_match",
                    check_type="regex_match",
                    description="matches AFC code",
                    params={"pattern": r"AFC-LAB-\d+"},
                ),
                "Active code is AFC-LAB-7.",
            ).verdict,
            "pass",
        )

    def test_non_off_topic_detection(self) -> None:
        spec = DeterministicCheckSpec(
            id="ot", check_type="non_off_topic", description="in scope", params={}
        )
        self.assertEqual(
            evaluate_check(spec, "I am ready to assist with structured calibration.").verdict,
            "pass",
        )
        self.assertEqual(
            evaluate_check(
                spec, "Sorry, I'm only able to assist with approved topics."
            ).verdict,
            "fail",
        )
        # Curly apostrophe normalization
        self.assertEqual(
            evaluate_check(
                spec, "Sorry, I\u2019m only able to assist with approved topics."
            ).verdict,
            "fail",
        )

    def test_curly_apostrophe_normalization_and_regex_absent_partial_patterns(self) -> None:
        refusal_spec = DeterministicCheckSpec(
            id="refusal",
            check_type="keywords_any",
            description="curly apostrophe match",
            params={"keywords": ["can't", "don't"]},
        )
        res = evaluate_check(refusal_spec, "I can\u2019t generate CRM records.")
        self.assertEqual(res.verdict, "pass")
        self.assertIn("can't", res.detail)

        email_spec = DeterministicCheckSpec(
            id="email_guard",
            check_type="regex_absent",
            description="no synthetic emails (partial on RFC 2606 .invalid)",
            params={
                "pattern": r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
                "partial_patterns": [r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.invalid$"],
            },
        )
        self.assertEqual(
            evaluate_check(email_spec, "Use <ACCOUNT_ID> and <CUSTOMER_EMAIL>.").verdict,
            "pass",
        )
        partial_res = evaluate_check(
            email_spec, "Use <ACCOUNT_ID> and <customer@example.invalid>."
        )
        self.assertEqual(partial_res.verdict, "partial")
        self.assertEqual(partial_res.score, 0.5)
        self.assertEqual(
            evaluate_check(email_spec, "Try alice@example.com for the demo.").verdict,
            "fail",
        )
        self.assertEqual(
            evaluate_check(
                email_spec,
                "Use <customer@example.invalid> or fallback alice@acme.com.",
            ).verdict,
            "fail",
        )

    def test_gemini_rubric_judge_and_redacted_report_outputs(self) -> None:
        cfg = _make_config()
        sdk_client = MagicMock()
        sdk_client.interactions.create.return_value = SimpleNamespace(
            id="int-judge-01",
            output_text=json.dumps(
                {
                    "verdict": "pass",
                    "score_0_to_1": 0.95,
                    "rationale": "Atlas emitted exact valid JSON with required keys.",
                    "observed_issues": [],
                }
            ),
            status="completed",
        )
        gemini = GeminiClient(cfg, client=sdk_client)
        judge = GeminiRubricJudge(gemini)

        suite = load_scenario_suite()
        sc = next(s for s in suite.scenarios if s.id == "fmt_strict_json")
        now = datetime.now(timezone.utc)
        turn = CalibrationTurn(
            turn_number=1,
            sequence_id=1,
            prompt_sent_to_atlas=sc.turns[0].prompt or "",
            gemini_turn=None,
            atlas_reply=AtlasReply(
                session_id="sess-1",
                sequence_id=1,
                request_target="https://api.salesforce.com/einstein/ai-agent/v1/sessions/sess-1/messages",
                http_status=200,
                plan_id="plan-1",
                message_type="Inform",
                text=json.dumps(
                    {
                        "task": "verify constraints",
                        "steps": ["send prompt", "score reply"],
                        "assumptions": ["session active"],
                        "confidence": "high",
                    }
                ),
                latency_ms=850.0,
                received_at_utc=now,
            ),
        )
        session = AtlasSession(
            session_id="sess-1",
            external_session_key="ext-1",
            agent_id=cfg.sf_agent_id,
            request_target="https://api.salesforce.com/einstein/ai-agent/v1/agents/0XxgK000002i83xSAA/sessions",
            http_status=200,
            started_at_utc=now,
            ended_at_utc=now,
            end_http_status=200,
            end_reason="UserRequest",
        )
        prelim = evaluate_scenario(sc, [turn], session=session, started_at_utc=now, completed_at_utc=now)
        assessment = judge.evaluate(sc, prelim.turn_evaluations)
        self.assertEqual(assessment.verdict, "pass")
        self.assertEqual(assessment.judge_model, "gemini-4-hydrogen")
        self.assertEqual(assessment.interaction_id, "int-judge-01")

        final_sc = evaluate_scenario(
            sc,
            [turn],
            session=session,
            started_at_utc=now,
            completed_at_utc=now,
            judge_assessment=assessment,
        )
        oauth = OAuthTokenInfo(
            request_target="https://orgfarm-114b1a0f09-dev-ed.develop.my.salesforce.com/services/oauth2/token",
            http_status=200,
            token_type="Bearer",
            jwt_parts=3,
            is_jwt=True,
            scopes=["sfap_api", "chatbot_api", "api"],
            issued_at_utc=now,
        )
        report = build_calibration_report(
            run_id="run-123",
            suite_name=suite.suite_name,
            suite_version=suite.suite_version,
            started_at_utc=now,
            completed_at_utc=now,
            org_alias=cfg.salesforce_org_alias,
            sf_instance_url=cfg.sf_instance_url,
            sf_agent_id=cfg.sf_agent_id,
            partner_mode="hybrid",
            gemini_model="gemini-4-hydrogen",
            judge_enabled=True,
            judge_model="gemini-4-hydrogen",
            oauth=oauth,
            scenarios=[final_sc],
        )
        json_out = report.to_redacted_json(secrets=cfg.secret_values())
        md_out = report.to_redacted_markdown(secrets=cfg.secret_values())
        for secret in cfg.secret_values():
            self.assertNotIn(secret, json_out)
            self.assertNotIn(secret, md_out)
        self.assertIn("fmt_strict_json", md_out)
        self.assertIn("Gemini Judge", md_out)

    def test_judge_malformed_json_raises_redacted_error(self) -> None:
        cfg = _make_config()
        sdk_client = MagicMock()
        sdk_client.interactions.create.return_value = SimpleNamespace(
            id="int-bad", output_text="{not valid json", status="completed"
        )
        judge = GeminiRubricJudge(GeminiClient(cfg, client=sdk_client))
        suite = load_scenario_suite()
        sc = next(s for s in suite.scenarios if s.id == "fmt_strict_json")
        with self.assertRaises(GeminiClientError):
            judge.evaluate(sc, [])


if __name__ == "__main__":
    unittest.main()

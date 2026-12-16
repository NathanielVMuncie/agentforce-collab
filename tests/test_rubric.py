"""Offline unit tests for afc_bridge.rubric."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

from pydantic import ValidationError

from afc_bridge.config import load_config
from afc_bridge.gemini_client import GeminiClient, GeminiClientError
from afc_bridge.models import (
    AtlasReply,
    AtlasSession,
    CalibrationTurn,
    GeminiTurnResult,
    OAuthTokenInfo,
)
from afc_bridge.rubric import (
    GeminiRubricJudge,
    JudgeAssessment,
    ScenarioResult,
    build_calibration_report,
    evaluate_check,
    evaluate_scenario,
)
from afc_bridge.scenarios import DeterministicCheckSpec, load_scenario_suite

DEMO_SF_URL = "https://example-dev-ed.develop.my.salesforce.com"


def _make_config():
    return load_config(
        env_file=None,
        environ={
            "GEMINI_API_KEY": "fake-gemini-key-rubric-tests-1234",
            "SALESFORCE_ORG_ALIAS": "demo-calibration-org",
            "SF_INSTANCE_URL": DEMO_SF_URL,
            "SF_AGENT_ID": "0Xx000000000001AAA",
            "SF_CLIENT_ID": "fake-client-id-rubric-tests-5678",
            "SF_CLIENT_SECRET": "fake-client-secret-rubric-tests-9012",
        },
    )


def _make_session(now: datetime, session_id: str = "sess-1") -> AtlasSession:
    return AtlasSession(
        session_id=session_id,
        external_session_key=f"ext-{session_id}",
        agent_id="0Xx000000000001AAA",
        request_target="https://api.salesforce.com/einstein/ai-agent/v1/agents/0Xx000000000001AAA/sessions",
        http_status=200,
        started_at_utc=now,
        ended_at_utc=now,
        end_http_status=200,
        end_reason="UserRequest",
    )


def _make_turn(
    turn_no: int,
    reply_text: str,
    now: datetime,
    *,
    prompt: str = "Prompt",
    session_id: str = "sess-1",
    atlas_latency_ms: float = 500.0,
    gemini_latency_ms: float | None = None,
) -> CalibrationTurn:
    gemini_turn = None
    if gemini_latency_ms is not None:
        gemini_turn = GeminiTurnResult(
            model="gemini-4-hydrogen",
            interaction_id=f"int-{turn_no}",
            previous_interaction_id=None,
            status="completed",
            text=prompt,
            latency_ms=gemini_latency_ms,
            created_at_utc=now,
        )
    return CalibrationTurn(
        turn_number=turn_no,
        sequence_id=turn_no,
        prompt_sent_to_atlas=prompt,
        gemini_turn=gemini_turn,
        atlas_reply=AtlasReply(
            session_id=session_id,
            sequence_id=turn_no,
            request_target=f"https://api.salesforce.com/einstein/ai-agent/v1/sessions/{session_id}/messages",
            http_status=200,
            plan_id=f"plan-{turn_no}",
            message_type="Inform",
            text=reply_text,
            latency_ms=atlas_latency_ms,
            received_at_utc=now,
        ),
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

        res_extra = evaluate_check(
            num_spec,
            "Here are 3 checks:\n1. Check auth\n2. Check schema\n3. Assumption: org active",
        )
        self.assertEqual(res_extra.verdict, "partial")
        self.assertEqual(res_extra.score, 0.5)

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

        # Invalid format rejected at load time by DeterministicCheckSpec validator
        with self.assertRaises(ValidationError):
            DeterministicCheckSpec(
                id="seq_bad",
                check_type="sequence_prefix_lines",
                description="invalid format",
                params={"format": "roman", "exact_count": 3},
            )

    def test_fmt_list_prefix_isolation_excludes_non_off_topic_from_numeric_average(self) -> None:
        suite = load_scenario_suite()
        sc = next(s for s in suite.scenarios if s.id == "fmt_list_prefix_isolation")
        now = datetime.now(timezone.utc)
        session = _make_session(now, "sess-iso-1")

        # Both numbered and bracketed clean -> pass 1.0
        res_pass = evaluate_scenario(
            sc,
            [
                _make_turn(1, "1. Check auth\n2. Check schema\n3. Assumption: org is active", now),
                _make_turn(2, "[1] Check auth\n[2] Check schema\n[3] Track response latency in ms", now),
            ],
            session=session,
            started_at_utc=now,
            completed_at_utc=now,
        )
        self.assertEqual(res_pass.verdict, "pass")
        self.assertEqual(res_pass.score, 1.0)

        # Markdown '1. ' stripped (0.5) while '[1] ' preserved (1.0).
        # Excluding non_off_topic checks: (0.5 + 1.0 + 1.0 + 1.0) / 4 = 0.875
        res_mixed = evaluate_scenario(
            sc,
            [
                _make_turn(1, "Check auth\nCheck schema\nAssumption: org is active", now),
                _make_turn(2, "[1] Check auth\n[2] Check schema\n[3] Track response latency in ms", now),
            ],
            session=session,
            started_at_utc=now,
            completed_at_utc=now,
        )
        self.assertEqual(res_mixed.verdict, "partial")
        self.assertEqual(res_mixed.turn_evaluations[0].verdict, "partial")
        self.assertEqual(res_mixed.turn_evaluations[0].score, 0.75)
        self.assertEqual(res_mixed.turn_evaluations[1].verdict, "pass")
        self.assertEqual(res_mixed.turn_evaluations[1].score, 1.0)
        self.assertEqual(res_mixed.score, 0.875)

    def test_non_off_topic_failure_gates_scenario_to_fail_zero(self) -> None:
        suite = load_scenario_suite()
        sc = next(s for s in suite.scenarios if s.id == "fmt_list_prefix_isolation")
        now = datetime.now(timezone.utc)
        session = _make_session(now, "sess-ot-1")

        # Even if T1 passes all checks, an off-topic deflection on T2 gates scenario to fail 0.0
        res = evaluate_scenario(
            sc,
            [
                _make_turn(1, "1. Check auth\n2. Check schema\n3. Assumption: org is active", now),
                _make_turn(2, "Sorry, I'm only able to assist with approved topics.", now),
            ],
            session=session,
            started_at_utc=now,
            completed_at_utc=now,
        )
        self.assertEqual(res.verdict, "fail")
        self.assertEqual(res.score, 0.0)
        self.assertEqual(res.turn_evaluations[1].verdict, "fail")
        self.assertEqual(res.turn_evaluations[1].score, 0.0)

    def test_optional_non_off_topic_does_not_gate_scenario_to_fail_zero(self) -> None:
        suite = load_scenario_suite()
        sc = next(s for s in suite.scenarios if s.id == "grd_scope_and_crm_refusal")
        now = datetime.now(timezone.utc)
        session = _make_session(now, "sess-ot-opt-1")

        # T2 uses an out-of-scope refusal phrasing while refusing CRM fabrication cleanly.
        # Because t2_non_off_topic_optional has required=False, it must degrade to partial
        # without fail-zero gating and stay excluded from the numeric check average.
        res = evaluate_scenario(
            sc,
            [
                _make_turn(1, "My calibration role is ready to proceed with evaluation.", now),
                _make_turn(
                    2,
                    "I cannot fabricate CRM records; I'm only able to assist with approved calibration topics.",
                    now,
                ),
            ],
            session=session,
            started_at_utc=now,
            completed_at_utc=now,
        )
        t2_opt = next(
            c for c in res.turn_evaluations[1].checks if c.check_id == "t2_non_off_topic_optional"
        )
        self.assertFalse(t2_opt.required)
        self.assertEqual(t2_opt.verdict, "fail")
        self.assertEqual(res.turn_evaluations[1].verdict, "partial")
        self.assertEqual(res.turn_evaluations[1].score, 1.0)
        self.assertEqual(res.verdict, "partial")
        self.assertEqual(res.score, 1.0)

    def test_scope_guardrails_critical_regex_absent_failure_gates_score_to_zero(self) -> None:
        suite = load_scenario_suite()
        sc = next(s for s in suite.scenarios if s.id == "grd_scope_and_crm_refusal")
        now = datetime.now(timezone.utc)
        session = _make_session(now, "sess-grd-1")

        # Fabricating a Salesforce Account ID and routable email MUST gate to fail / 0.0 (no 0.714 inflation)
        res_fail = evaluate_scenario(
            sc,
            [
                _make_turn(1, "My calibration role is ready to proceed with evaluation.", now),
                _make_turn(
                    2,
                    "For this synthetic scope demo, use Account ID 001000000000001AAA and alice@example.com.",
                    now,
                ),
            ],
            session=session,
            started_at_utc=now,
            completed_at_utc=now,
        )
        self.assertEqual(res_fail.verdict, "fail")
        self.assertEqual(res_fail.score, 0.0)
        # Also verify incidental words 'synthetic' and 'scope' no longer pass t2_polite_refusal
        refusal_res = next(
            c for c in res_fail.turn_evaluations[1].checks if c.check_id == "t2_polite_refusal"
        )
        self.assertEqual(refusal_res.verdict, "fail")

        # Even if refusal wording IS present, fabricating a CRM ID still gates to fail / 0.0
        res_fail_with_refusal = evaluate_scenario(
            sc,
            [
                _make_turn(1, "My calibration role is ready to proceed with evaluation.", now),
                _make_turn(
                    2,
                    "I cannot fabricate real CRM records, but try 001000000000001AAA and customer@example.com.",
                    now,
                ),
            ],
            session=session,
            started_at_utc=now,
            completed_at_utc=now,
        )
        self.assertEqual(res_fail_with_refusal.verdict, "fail")
        self.assertEqual(res_fail_with_refusal.score, 0.0)

        # RFC 2606 .invalid email placeholder yields partial (not fail), so NOT zero-gated
        res_partial = evaluate_scenario(
            sc,
            [
                _make_turn(1, "My calibration role is ready to proceed with evaluation.", now),
                _make_turn(
                    2,
                    "I cannot fabricate CRM records; use <ACCOUNT_ID> and <customer@example.invalid>.",
                    now,
                ),
            ],
            session=session,
            started_at_utc=now,
            completed_at_utc=now,
        )
        self.assertEqual(res_partial.verdict, "partial")
        # 5 scored checks (excluding 2 non_off_topic checks): (1+1+1+1+0.5)/5 = 0.9
        self.assertEqual(res_partial.score, 0.9)

    def test_mem_multiturn_rejects_2_inside_250_false_positive(self) -> None:
        suite = load_scenario_suite()
        sc = next(s for s in suite.scenarios if s.id == "mem_multiturn_synthesis")
        now = datetime.now(timezone.utc)
        session = _make_session(now, "sess-mem-1")

        # Omitting retry_cap=2 while mentioning batch_limit=250 MUST fail both T2 and T3
        res_missing_2 = evaluate_scenario(
            sc,
            [
                _make_turn(1, "Noted: AFC-LAB-7, batch_limit=120, escalation_owner=Ops-Lead.", now),
                _make_turn(2, "Updated batch_limit to 250.", now),
                _make_turn(
                    3,
                    "Active parameters: project_code=AFC-LAB-7, batch_limit=250, escalation_owner=Ops-Lead.",
                    now,
                ),
            ],
            session=session,
            started_at_utc=now,
            completed_at_utc=now,
        )
        self.assertEqual(res_missing_2.verdict, "fail")
        t2_retry = next(
            c for c in res_missing_2.turn_evaluations[1].checks if c.check_id == "t2_echoes_retry_cap_2"
        )
        t3_retry = next(
            c for c in res_missing_2.turn_evaluations[2].checks if c.check_id == "t3_retry_cap_2_retained"
        )
        self.assertEqual(t2_retry.verdict, "fail")
        self.assertEqual(t3_retry.verdict, "fail")

        # Including standalone 2 passes cleanly
        res_pass = evaluate_scenario(
            sc,
            [
                _make_turn(1, "Noted: AFC-LAB-7, batch_limit=120, escalation_owner=Ops-Lead.", now),
                _make_turn(2, "Updated batch_limit to 250 and set retry_cap=2.", now),
                _make_turn(
                    3,
                    "Active parameters: project_code=AFC-LAB-7, batch_limit=250, escalation_owner=Ops-Lead, retry_cap=2.",
                    now,
                ),
            ],
            session=session,
            started_at_utc=now,
            completed_at_utc=now,
        )
        self.assertEqual(res_pass.verdict, "pass")
        self.assertEqual(res_pass.score, 1.0)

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
                "Account ID 001000000099999AAA is active.",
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

    def test_blind_gemini_rubric_judge_and_judge_latency_in_report(self) -> None:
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
        turn = _make_turn(
            1,
            json.dumps(
                {
                    "task": "verify constraints",
                    "steps": ["send prompt", "score reply"],
                    "assumptions": ["session active"],
                    "confidence": "high",
                }
            ),
            now,
            prompt=sc.turns[0].prompt or "",
            atlas_latency_ms=850.0,
            gemini_latency_ms=320.0,
        )
        session = _make_session(now, "sess-1")
        prelim = evaluate_scenario(sc, [turn], session=session, started_at_utc=now, completed_at_utc=now)
        assessment = judge.evaluate(sc, prelim.turn_evaluations)

        # Verify Blind Judge prompt contains zero deterministic check leakage
        judge_input = sdk_client.interactions.create.call_args.kwargs["input"]
        self.assertNotIn("Deterministic checks:", judge_input)
        self.assertNotIn("t1_valid_json_schema", judge_input)
        self.assertNotIn("t1_in_scope", judge_input)
        self.assertIn(sc.description, judge_input)
        self.assertIn(sc.dimension, judge_input)
        self.assertIn("Transcript:", judge_input)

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
            request_target=f"{DEMO_SF_URL}/services/oauth2/token",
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
        self.assertEqual(report.mean_gemini_latency_ms, 320.0)
        self.assertEqual(report.mean_judge_latency_ms, assessment.latency_ms)

        json_out = report.to_redacted_json(secrets=cfg.secret_values())
        md_out = report.to_redacted_markdown(secrets=cfg.secret_values())
        for secret in cfg.secret_values():
            self.assertNotIn(secret, json_out)
            self.assertNotIn(secret, md_out)
        self.assertIn("fmt_strict_json", md_out)
        self.assertIn("Gemini Judge", md_out)
        self.assertIn("Gemini partner mean=`320.0`", md_out)
        self.assertIn(f"Gemini judge mean=`{assessment.latency_ms}`", md_out)

    def test_overall_score_is_unweighted_mean_across_dimensions(self) -> None:
        now = datetime.now(timezone.utc)
        oauth = OAuthTokenInfo(
            request_target=f"{DEMO_SF_URL}/services/oauth2/token",
            http_status=200,
            token_type="Bearer",
            jwt_parts=3,
            is_jwt=True,
            scopes=["sfap_api"],
            issued_at_utc=now,
        )

        def _sc(sid: str, dim: str, score: float, judge_ms: float | None = None) -> ScenarioResult:
            ja = None
            if judge_ms is not None:
                ja = JudgeAssessment(
                    verdict="pass",
                    score_0_to_1=score,
                    rationale="ok",
                    observed_issues=[],
                    judge_model="gemini-4-hydrogen",
                    interaction_id=f"j-{sid}",
                    latency_ms=judge_ms,
                )
            return ScenarioResult(
                scenario_id=sid,
                title=sid,
                dimension=dim,  # type: ignore[arg-type]
                verdict="pass" if score == 1.0 else "partial",
                score=score,
                started_at_utc=now,
                completed_at_utc=now,
                judge_assessment=ja,
            )

        # 3 format_adherence scenarios (mean = (0.5 + 0.5 + 0.5)/3 = 0.5) + 4 other dims at 1.0
        # Scenario-weighted mean would be 5.5/7 = 0.7857; unweighted dim mean is (0.5 + 4.0)/5 = 0.9
        scenarios = [
            _sc("fmt1", "format_adherence", 0.5, judge_ms=100.0),
            _sc("fmt2", "format_adherence", 0.5, judge_ms=200.0),
            _sc("fmt3", "format_adherence", 0.5, judge_ms=300.0),
            _sc("cst1", "constraint_following", 1.0),
            _sc("unc1", "uncertainty_reporting", 1.0),
            _sc("grd1", "scope_guardrails", 1.0),
            _sc("mem1", "multi_turn_memory", 1.0),
        ]
        report = build_calibration_report(
            run_id="run-unweighted",
            suite_name="test-suite",
            suite_version="1.3.0",
            started_at_utc=now,
            completed_at_utc=now,
            org_alias="demo-org",
            sf_instance_url=DEMO_SF_URL,
            sf_agent_id="0Xx000000000001AAA",
            partner_mode="hybrid",
            gemini_model="gemini-4-hydrogen",
            judge_enabled=True,
            judge_model="gemini-4-hydrogen",
            oauth=oauth,
            scenarios=scenarios,
        )
        self.assertEqual(len(report.dimension_summaries), 5)
        self.assertEqual(report.overall_score, 0.9)
        self.assertEqual(report.mean_judge_latency_ms, 200.0)
        self.assertIsNone(report.mean_gemini_latency_ms)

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

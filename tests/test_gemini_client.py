"""Offline unit tests for afc_bridge.gemini_client."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from google.genai import types

from afc_bridge.config import AFCConfig, load_config
from afc_bridge.gemini_client import (
    DEFAULT_RETRY_ATTEMPTS,
    DEFAULT_RETRY_INITIAL_DELAY_SECONDS,
    DEFAULT_RETRY_MAX_DELAY_SECONDS,
    DEFAULT_SYSTEM_INSTRUCTION,
    GeminiClient,
    GeminiClientError,
)


def _make_config(**overrides: str) -> AFCConfig:
    env = {
        "GEMINI_API_KEY": "fake-gemini-key-secret-value-9999",
        "SALESFORCE_ORG_ALIAS": "agentforce-collab",
        "SF_INSTANCE_URL": "https://orgfarm-114b1a0f09-dev-ed.develop.my.salesforce.com",
        "SF_AGENT_ID": "0XxgK000002i83xSAA",
        "SF_CLIENT_ID": "fake-client-id-gemini-tests-5678",
        "SF_CLIENT_SECRET": "fake-client-secret-gemini-tests-9012",
    }
    env.update(overrides)
    return load_config(env_file=None, environ=env)


class TestGeminiClient(unittest.TestCase):
    def test_interactions_api_chaining_and_per_turn_system_instruction(self) -> None:
        sdk_client = MagicMock()
        sdk_client.interactions.create.side_effect = [
            SimpleNamespace(id="int-001", output_text="Turn 1 prompt", status="completed"),
            SimpleNamespace(id="int-002", output_text="Turn 2 follow-up", status="completed"),
        ]

        client = GeminiClient(_make_config(), client=sdk_client)
        r1 = client.generate_turn("Start calibration")
        r2 = client.generate_turn("Follow up on reply")

        self.assertEqual(r1.interaction_id, "int-001")
        self.assertIsNone(r1.previous_interaction_id)
        self.assertEqual(r1.text, "Turn 1 prompt")

        self.assertEqual(r2.interaction_id, "int-002")
        self.assertEqual(r2.previous_interaction_id, "int-001")
        self.assertEqual(r2.text, "Turn 2 follow-up")
        self.assertEqual(client.last_interaction_id, "int-002")

        first_kwargs = sdk_client.interactions.create.call_args_list[0].kwargs
        second_kwargs = sdk_client.interactions.create.call_args_list[1].kwargs

        self.assertEqual(first_kwargs["model"], "gemini-4-hydrogen")
        self.assertEqual(first_kwargs["system_instruction"], DEFAULT_SYSTEM_INSTRUCTION)
        self.assertEqual(first_kwargs["timeout"], 30.0)
        self.assertNotIn("previous_interaction_id", first_kwargs)

        self.assertEqual(second_kwargs["model"], "gemini-4-hydrogen")
        self.assertEqual(second_kwargs["system_instruction"], DEFAULT_SYSTEM_INSTRUCTION)
        self.assertEqual(second_kwargs["timeout"], 30.0)
        self.assertEqual(second_kwargs["previous_interaction_id"], "int-001")

    def test_reset_conversation_clears_chaining(self) -> None:
        sdk_client = MagicMock()
        sdk_client.interactions.create.side_effect = [
            SimpleNamespace(id="int-a", output_text="First", status="completed"),
            SimpleNamespace(id="int-b", output_text="Fresh", status="completed"),
        ]

        client = GeminiClient(_make_config(), client=sdk_client)
        client.generate_turn("Hello")
        client.reset_conversation()
        r2 = client.generate_turn("New thread")

        self.assertIsNone(r2.previous_interaction_id)
        self.assertNotIn("previous_interaction_id", sdk_client.interactions.create.call_args.kwargs)

    def test_blocks_deprecated_model_override(self) -> None:
        with self.assertRaises(ValueError):
            GeminiClient(_make_config(), model="gemini-2.5-flash", client=MagicMock())
        with self.assertRaises(ValueError):
            GeminiClient(_make_config(), model="gemini-2.0-flash", client=MagicMock())

    def test_sdk_error_redacts_api_key(self) -> None:
        cfg = _make_config()
        sdk_client = MagicMock()
        sdk_client.interactions.create.side_effect = RuntimeError(
            f"HTTP 403 for api_key={cfg.gemini_api_key.get_secret_value()}"
        )
        client = GeminiClient(cfg, client=sdk_client)

        with self.assertRaises(GeminiClientError) as ctx:
            client.generate_turn("Test redaction")
        self.assertNotIn(cfg.gemini_api_key.get_secret_value(), str(ctx.exception))
        self.assertIn("[REDACTED]", str(ctx.exception))
        self.assertNotIn(cfg.gemini_api_key.get_secret_value(), repr(client))

    def test_empty_output_text_raises(self) -> None:
        sdk_client = MagicMock()
        sdk_client.interactions.create.return_value = SimpleNamespace(
            id="int-empty", output_text="   ", status="completed"
        )
        client = GeminiClient(_make_config(), client=sdk_client)
        with self.assertRaises(GeminiClientError):
            client.generate_turn("Prompt")

    def test_forwards_custom_timeout_to_interactions_create(self) -> None:
        sdk_client = MagicMock()
        sdk_client.interactions.create.return_value = SimpleNamespace(
            id="int-to", output_text="Bounded timeout reply", status="completed"
        )
        cfg = _make_config(REQUEST_TIMEOUT_SECONDS="12.5")
        client = GeminiClient(cfg, client=sdk_client)

        client.generate_turn("Check timeout forwarding")

        self.assertEqual(sdk_client.interactions.create.call_args.kwargs["timeout"], 12.5)

    def test_owned_client_constructs_bounded_http_options_and_retries(self) -> None:
        cfg = _make_config(REQUEST_TIMEOUT_SECONDS="15.0")
        mock_sdk_instance = MagicMock()
        mock_sdk_instance.interactions.create.return_value = SimpleNamespace(
            id="int-http", output_text="Bounded retry reply", status="completed"
        )

        with patch("afc_bridge.gemini_client.genai.Client", return_value=mock_sdk_instance) as mock_ctor:
            with GeminiClient(cfg) as client:
                result = client.generate_turn("Verify HttpOptions")

        self.assertEqual(result.interaction_id, "int-http")
        mock_ctor.assert_called_once()
        ctor_kwargs = mock_ctor.call_args.kwargs
        self.assertEqual(ctor_kwargs["api_key"], cfg.gemini_api_key.get_secret_value())

        http_opts = ctor_kwargs["http_options"]
        self.assertIsInstance(http_opts, types.HttpOptions)
        self.assertEqual(http_opts.timeout, 15000)
        self.assertIsInstance(http_opts.retry_options, types.HttpRetryOptions)
        self.assertEqual(http_opts.retry_options.attempts, DEFAULT_RETRY_ATTEMPTS)
        self.assertEqual(http_opts.retry_options.initial_delay, DEFAULT_RETRY_INITIAL_DELAY_SECONDS)
        self.assertEqual(http_opts.retry_options.max_delay, DEFAULT_RETRY_MAX_DELAY_SECONDS)

        self.assertEqual(mock_sdk_instance.interactions.create.call_args.kwargs["timeout"], 15.0)
        mock_sdk_instance.close.assert_called_once()

    def test_generate_structured_forwards_response_format_and_parses_model(self) -> None:
        from pydantic import BaseModel

        class _SampleSchema(BaseModel):
            verdict: str
            score: float

        sdk_client = MagicMock()
        sdk_client.interactions.create.return_value = SimpleNamespace(
            id="int-struct-1",
            output_text='{"verdict": "pass", "score": 0.9}',
            status="completed",
        )
        client = GeminiClient(_make_config(), client=sdk_client)
        parsed, turn = client.generate_structured("Score this", _SampleSchema)

        self.assertEqual(parsed.verdict, "pass")
        self.assertEqual(parsed.score, 0.9)
        self.assertEqual(turn.interaction_id, "int-struct-1")
        sent_kwargs = sdk_client.interactions.create.call_args.kwargs
        self.assertEqual(sent_kwargs["response_format"]["type"], "text")
        self.assertEqual(sent_kwargs["response_format"]["mime_type"], "application/json")
        self.assertIn("properties", sent_kwargs["response_format"]["schema"])

    def test_generate_structured_invalid_json_raises_redacted_error(self) -> None:
        from pydantic import BaseModel

        class _SampleSchema(BaseModel):
            verdict: str

        cfg = _make_config()
        sdk_client = MagicMock()
        sdk_client.interactions.create.return_value = SimpleNamespace(
            id="int-struct-bad",
            output_text=f"broken {cfg.gemini_api_key.get_secret_value()}",
            status="completed",
        )
        client = GeminiClient(cfg, client=sdk_client)
        with self.assertRaises(GeminiClientError) as ctx:
            client.generate_structured("Score this", _SampleSchema)
        self.assertNotIn(cfg.gemini_api_key.get_secret_value(), str(ctx.exception))

    def test_generate_structured_preserves_interaction_chain(self) -> None:
        from pydantic import BaseModel

        class _SampleSchema(BaseModel):
            verdict: str

        sdk_client = MagicMock()
        sdk_client.interactions.create.side_effect = [
            SimpleNamespace(id="turn-1", output_text="Turn 1 prompt", status="completed"),
            SimpleNamespace(id="judge-1", output_text='{"verdict": "pass"}', status="completed"),
            SimpleNamespace(id="turn-2", output_text="Turn 2 follow-up", status="completed"),
        ]

        client = GeminiClient(_make_config(), client=sdk_client)
        r1 = client.generate_turn("Start calibration")
        self.assertEqual(r1.interaction_id, "turn-1")
        self.assertEqual(client.last_interaction_id, "turn-1")

        parsed, judge_turn = client.generate_structured(
            "Score this", _SampleSchema, use_previous=False
        )
        self.assertEqual(parsed.verdict, "pass")
        self.assertEqual(judge_turn.interaction_id, "judge-1")
        self.assertIsNone(judge_turn.previous_interaction_id)
        self.assertEqual(client.last_interaction_id, "turn-1")

        r2 = client.generate_turn("Continue calibration")
        self.assertEqual(r2.interaction_id, "turn-2")
        self.assertEqual(r2.previous_interaction_id, "turn-1")
        self.assertEqual(client.last_interaction_id, "turn-2")
        self.assertEqual(
            sdk_client.interactions.create.call_args_list[2].kwargs["previous_interaction_id"],
            "turn-1",
        )


if __name__ == "__main__":
    unittest.main()

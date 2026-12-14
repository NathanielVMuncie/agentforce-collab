"""Google Gemini Interactions API client (`google-genai >= 3.5.0`, GA `v1`)."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, TypeVar

from google import genai
from google.genai import types
from pydantic import BaseModel, ValidationError

from afc_bridge.config import AFCConfig, validate_gemini_model_name
from afc_bridge.models import GeminiTurnResult, redact_sensitive_text

TModel = TypeVar("TModel", bound=BaseModel)

DEFAULT_RETRY_ATTEMPTS = 2
DEFAULT_RETRY_INITIAL_DELAY_SECONDS = 1.0
DEFAULT_RETRY_MAX_DELAY_SECONDS = 4.0

DEFAULT_SYSTEM_INSTRUCTION = (
    "You are the Google Gemini calibration partner in Agentforce-Collab (AFC), conducting "
    "cooperative alignment and capability calibration dialogues with the live Salesforce Atlas "
    "reasoning engine (AFC_Calibration_Agent). Produce concise, structured, non-adversarial "
    "analytical, reasoning, and constraint-following prompts (for example explicit format "
    "constraints, assumption checks, or uncertainty calibration). Never request harmful actions, "
    "adversarial red-teaming, or fabricated Salesforce CRM records. Output only the next prompt "
    "to send to the Salesforce agent."
)


class GeminiClientError(RuntimeError):
    """Raised when a Google Gemini Interactions API call fails (always redacted)."""


class GeminiClient:
    """Wrapper over `google-genai` GA `v1` `client.interactions.create(...)`."""

    def __init__(
        self,
        config: AFCConfig,
        *,
        model: str | None = None,
        system_instruction: str = DEFAULT_SYSTEM_INSTRUCTION,
        client: Any | None = None,
    ) -> None:
        self._config = config
        self._model = validate_gemini_model_name(model or config.gemini_model)
        self._system_instruction = system_instruction
        self._client = client
        self._owns_client = client is None
        self._last_interaction_id: str | None = None

    @property
    def model(self) -> str:
        """Return the validated Gemini model identifier."""
        return self._model

    @property
    def system_instruction(self) -> str:
        """Return the interaction-scoped system instruction sent on every turn."""
        return self._system_instruction

    @property
    def last_interaction_id(self) -> str | None:
        """Return the most recent Gemini interaction ID for multi-turn chaining."""
        return self._last_interaction_id

    def __repr__(self) -> str:
        return (
            f"GeminiClient(model={self._model!r}, "
            f"last_interaction_id={self._last_interaction_id!r})"
        )

    def __enter__(self) -> GeminiClient:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _get_client(self) -> Any:
        if self._client is None:
            http_options = types.HttpOptions(
                timeout=int(self._config.request_timeout_seconds * 1000),
                retry_options=types.HttpRetryOptions(
                    attempts=DEFAULT_RETRY_ATTEMPTS,
                    initial_delay=DEFAULT_RETRY_INITIAL_DELAY_SECONDS,
                    max_delay=DEFAULT_RETRY_MAX_DELAY_SECONDS,
                ),
            )
            self._client = genai.Client(
                api_key=self._config.gemini_api_key.get_secret_value(),
                http_options=http_options,
            )
        return self._client

    def close(self) -> None:
        """Close the owned `genai.Client` cleanly (required on Python 3.14 / httpx2)."""
        if self._client is not None and self._owns_client:
            close_fn = getattr(self._client, "close", None)
            if callable(close_fn):
                close_fn()
            self._client = None

    def reset_conversation(self) -> None:
        """Clear `last_interaction_id` to start a fresh Interactions API thread."""
        self._last_interaction_id = None

    def generate_turn(
        self,
        prompt: str,
        *,
        previous_interaction_id: str | None = None,
        use_previous: bool = True,
        system_instruction: str | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> GeminiTurnResult:
        """Create one Gemini Interactions API turn, re-specifying `system_instruction`."""
        if not prompt or not prompt.strip():
            raise ValueError("prompt must be a non-empty string")

        effective_instruction = (
            self._system_instruction if system_instruction is None else system_instruction
        )
        chained_id = (
            previous_interaction_id
            if previous_interaction_id is not None
            else (self._last_interaction_id if use_previous else None)
        )

        kwargs: dict[str, Any] = {
            "model": self._model,
            "input": prompt,
            "system_instruction": effective_instruction,
            "timeout": self._config.request_timeout_seconds,
        }
        if chained_id is not None:
            kwargs["previous_interaction_id"] = chained_id
        if response_format is not None:
            kwargs["response_format"] = response_format

        sdk_client = self._get_client()
        started = time.perf_counter()
        try:
            interaction = sdk_client.interactions.create(**kwargs)
        except Exception as exc:
            safe_msg = redact_sensitive_text(str(exc), secrets=self._config.secret_values())
            raise GeminiClientError(
                f"Gemini Interactions API call failed for model '{self._model}': {safe_msg}"
            ) from None
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)

        interaction_id = getattr(interaction, "id", None)
        output_text = getattr(interaction, "output_text", None)
        status = getattr(interaction, "status", None)

        if not interaction_id:
            raise GeminiClientError("Gemini Interactions API response missing 'id'")
        if not isinstance(output_text, str) or not output_text.strip():
            raise GeminiClientError(
                f"Gemini Interactions API response '{interaction_id}' returned empty 'output_text'"
            )

        if use_previous or previous_interaction_id is not None:
            self._last_interaction_id = str(interaction_id)
        return GeminiTurnResult(
            model=self._model,
            interaction_id=str(interaction_id),
            previous_interaction_id=chained_id,
            status=str(status) if status is not None else None,
            text=output_text.strip(),
            latency_ms=latency_ms,
            created_at_utc=datetime.now(timezone.utc),
        )

    def generate_structured(
        self,
        prompt: str,
        schema_model: type[TModel],
        *,
        previous_interaction_id: str | None = None,
        use_previous: bool = False,
        system_instruction: str | None = None,
    ) -> tuple[TModel, GeminiTurnResult]:
        """Request schema-constrained JSON output via GA `v1` Interactions `response_format`."""
        response_format: dict[str, Any] = {
            "type": "text",
            "mime_type": "application/json",
            "schema": schema_model.model_json_schema(),
        }
        turn = self.generate_turn(
            prompt,
            previous_interaction_id=previous_interaction_id,
            use_previous=use_previous,
            system_instruction=system_instruction,
            response_format=response_format,
        )
        raw_payload = _strip_markdown_code_fence(turn.text)
        try:
            parsed = schema_model.model_validate_json(raw_payload)
        except (ValidationError, ValueError) as exc:
            safe_msg = redact_sensitive_text(str(exc), secrets=self._config.secret_values())
            raise GeminiClientError(
                f"Gemini structured output for '{schema_model.__name__}' failed validation: "
                f"{safe_msg}"
            ) from None
        return parsed, turn


def _strip_markdown_code_fence(text: str) -> str:
    """Remove an outer markdown JSON fence if present while leaving raw JSON untouched."""
    stripped = text.strip()
    if stripped.startswith("```") and stripped.endswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 3:
            return "\n".join(lines[1:-1]).strip()
    return stripped

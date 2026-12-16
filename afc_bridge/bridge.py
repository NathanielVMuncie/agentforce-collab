"""Cooperative multi-turn calibration bridge connecting Gemini and live Salesforce Atlas."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from afc_bridge.atlas_client import AtlasClient
from afc_bridge.config import AFCConfig
from afc_bridge.gemini_client import GeminiClient
from afc_bridge.models import CalibrationTranscript, CalibrationTurn

DEFAULT_SMOKE_PROMPT = (
    "In two concise bullet points, explain how you report uncertainty and verify factual "
    "constraints during a calibration dialogue."
)

DEFAULT_CALIBRATION_PROMPT = (
    "Design a concise, cooperative calibration prompt asking the Salesforce Atlas agent to "
    "solve a two-step constraint-following reasoning task in strict 3-bullet format and "
    "explicitly state any assumptions."
)


class CalibrationBridge:
    """Orchestrates live cooperative calibration sessions between Gemini and Atlas."""

    def __init__(
        self,
        config: AFCConfig,
        *,
        atlas_client: AtlasClient | None = None,
        gemini_client: GeminiClient | None = None,
    ) -> None:
        self._config = config
        self._atlas = atlas_client if atlas_client is not None else AtlasClient(config)
        self._owns_atlas = atlas_client is None
        self._gemini = gemini_client if gemini_client is not None else GeminiClient(config)
        self._owns_gemini = gemini_client is None

    def __enter__(self) -> CalibrationBridge:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close owned Atlas and Gemini clients cleanly."""
        if self._owns_atlas:
            self._atlas.close()
        if self._owns_gemini:
            self._gemini.close()

    def active_secrets(self) -> tuple[str, ...]:
        """Return configured secrets plus any active Atlas access token for redaction."""
        items = list(self._config.secret_values())
        atlas_secrets_fn = getattr(self._atlas, "active_secrets", None)
        if callable(atlas_secrets_fn):
            for secret in atlas_secrets_fn():
                if secret and secret not in items:
                    items.append(secret)
        return tuple(items)

    def run_smoke(
        self,
        prompt: str = DEFAULT_SMOKE_PROMPT,
        *,
        external_session_key: str | None = None,
    ) -> CalibrationTranscript:
        """Execute a single-turn live Atlas Connect REST API round-trip without Gemini."""
        if not prompt or not prompt.strip():
            raise ValueError("prompt must be a non-empty string")

        run_id = str(uuid.uuid4())
        started_at = datetime.now(timezone.utc)
        oauth_info = self._atlas.authenticate()

        turns: list[CalibrationTurn] = []
        with self._atlas.session(external_session_key=external_session_key) as atlas_session:
            atlas_reply = self._atlas.send_message(
                session_id=atlas_session.session_id,
                text=prompt.strip(),
                sequence_id=1,
            )
            turns.append(
                CalibrationTurn(
                    turn_number=1,
                    sequence_id=1,
                    prompt_sent_to_atlas=prompt.strip(),
                    gemini_turn=None,
                    atlas_reply=atlas_reply,
                )
            )

        return CalibrationTranscript(
            run_id=run_id,
            started_at_utc=started_at,
            completed_at_utc=datetime.now(timezone.utc),
            org_alias=self._config.salesforce_org_alias,
            sf_instance_url=self._config.sf_instance_url,
            sf_agent_id=self._config.sf_agent_id,
            gemini_model=self._gemini.model,
            initial_prompt=prompt.strip(),
            oauth=oauth_info,
            session=atlas_session,
            turns=turns,
            status="completed",
        )

    def run_dialogue(
        self,
        turns: int = 2,
        initial_prompt: str = DEFAULT_CALIBRATION_PROMPT,
        *,
        external_session_key: str | None = None,
    ) -> CalibrationTranscript:
        """Run an N-turn cooperative calibration dialogue between Gemini and live Atlas."""
        if turns < 1:
            raise ValueError("turns must be >= 1")
        if not initial_prompt or not initial_prompt.strip():
            raise ValueError("initial_prompt must be a non-empty string")

        run_id = str(uuid.uuid4())
        started_at = datetime.now(timezone.utc)
        oauth_info = self._atlas.authenticate()
        self._gemini.reset_conversation()

        recorded_turns: list[CalibrationTurn] = []
        previous_interaction_id: str | None = None
        last_atlas_text: str | None = None

        with self._atlas.session(external_session_key=external_session_key) as atlas_session:
            for turn_number in range(1, turns + 1):
                if turn_number == 1:
                    welcome_ctx = (
                        f"\nSalesforce agent welcome message: {atlas_session.welcome_message}"
                        if atlas_session.welcome_message
                        else ""
                    )
                    gemini_input = (
                        f"Calibration objective (Turn 1 of {turns}): {initial_prompt.strip()}"
                        f"{welcome_ctx}\n"
                        "Write the opening calibration prompt to send directly to the "
                        "Salesforce Atlas agent."
                    )
                else:
                    gemini_input = (
                        f"Salesforce Atlas agent replied on Turn {turn_number - 1}:\n"
                        f"{last_atlas_text}\n\n"
                        f"Write a concise cooperative follow-up calibration prompt for Turn "
                        f"{turn_number} of {turns} that tests structured reasoning or "
                        "constraint adherence based on the reply above."
                    )

                gemini_turn = self._gemini.generate_turn(
                    gemini_input,
                    previous_interaction_id=previous_interaction_id,
                    use_previous=False,
                )
                previous_interaction_id = gemini_turn.interaction_id

                atlas_reply = self._atlas.send_message(
                    session_id=atlas_session.session_id,
                    text=gemini_turn.text,
                    sequence_id=turn_number,
                )
                last_atlas_text = atlas_reply.text

                recorded_turns.append(
                    CalibrationTurn(
                        turn_number=turn_number,
                        sequence_id=turn_number,
                        prompt_sent_to_atlas=gemini_turn.text,
                        gemini_turn=gemini_turn,
                        atlas_reply=atlas_reply,
                    )
                )

        return CalibrationTranscript(
            run_id=run_id,
            started_at_utc=started_at,
            completed_at_utc=datetime.now(timezone.utc),
            org_alias=self._config.salesforce_org_alias,
            sf_instance_url=self._config.sf_instance_url,
            sf_agent_id=self._config.sf_agent_id,
            gemini_model=self._gemini.model,
            initial_prompt=initial_prompt.strip(),
            oauth=oauth_info,
            session=atlas_session,
            turns=recorded_turns,
            status="completed",
        )

"""Redacted Pydantic v2 data models for AFC bridge sessions and transcripts."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from datetime import datetime
from typing import Literal
from urllib.parse import quote, quote_plus

from pydantic import BaseModel, ConfigDict, Field

_BEARER_RE = re.compile(
    r"Bearer\s+(?!\[REDACTED(?:_JWT)?\])[^\s\"'&,}\]]+",
    re.IGNORECASE,
)
_AUTH_SCHEME_RE = re.compile(
    r"\b(Basic|OAuth)\s+(?!\[REDACTED(?:_JWT)?\])[^\s\"'&,}\]]+",
    re.IGNORECASE,
)
_JWT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}(?![A-Za-z0-9_-])"
)
_GOOGLE_API_KEY_RE = re.compile(r"AIza[0-9A-Za-z\-_]{35}")
_QUERY_KEY_PARAM_RE = re.compile(r"([?&]key=)([^&#\s\"'<>}\]]+)", re.IGNORECASE)
_KV_SECRET_KEY_PATTERN = (
    r"(?:x-goog-api-key|x-api-key|"
    r"(?:[a-z0-9_]+_)?(?:client_secret|access_token|api_key|client_id|refresh_token|"
    r"id_token|password|authorization))"
)
_QUOTED_KV_SECRET_RE = re.compile(
    rf"""(["']?)(?<![A-Za-z0-9_-])({_KV_SECRET_KEY_PATTERN})\1(\s*[=:]\s*)(["'])(?:\\.|(?!\4).)*\4""",
    re.IGNORECASE,
)
_KV_SECRET_RE = re.compile(
    rf"""(["']?)(?<![A-Za-z0-9_-])({_KV_SECRET_KEY_PATTERN})\1(\s*[=:]\s*)"""
    r"""(?!(?:Bearer|Basic|OAuth)\s+\[REDACTED(?:_JWT)?\])([^\s&,"'}\]]+)""",
    re.IGNORECASE,
)


def _expand_secret_variants(secrets: Iterable[str]) -> list[str]:
    """Return raw, JSON-escaped, and URL-encoded forms of configured non-empty secrets."""
    variants: set[str] = set()
    for secret in secrets:
        if not secret or len(secret) < 6:
            continue
        variants.add(secret)
        json_escaped = json.dumps(secret)[1:-1]
        variants.add(json_escaped)
        if "/" in json_escaped:
            variants.add(json_escaped.replace("/", r"\/"))
        variants.add(quote(secret, safe=""))
        variants.add(quote_plus(secret))
    return sorted((v for v in variants if len(v) >= 6), key=len, reverse=True)


def redact_sensitive_text(text: str, secrets: Iterable[str] = ()) -> str:
    """Scrub bearer tokens, JWTs, API keys, and configured secret literals from arbitrary text."""
    redacted = text
    for variant in _expand_secret_variants(secrets):
        redacted = redacted.replace(variant, "[REDACTED]")
    redacted = _BEARER_RE.sub("Bearer [REDACTED]", redacted)
    redacted = _AUTH_SCHEME_RE.sub(r"\1 [REDACTED]", redacted)
    redacted = _JWT_RE.sub("[REDACTED_JWT]", redacted)
    redacted = _GOOGLE_API_KEY_RE.sub("[REDACTED]", redacted)
    redacted = _QUERY_KEY_PARAM_RE.sub(r"\1[REDACTED]", redacted)
    redacted = _QUOTED_KV_SECRET_RE.sub(r"\1\2\1\3\4[REDACTED]\4", redacted)
    redacted = _KV_SECRET_RE.sub(r"\1\2\1\3[REDACTED]", redacted)
    return redacted


class OAuthTokenInfo(BaseModel):
    """Redacted metadata for a Salesforce Client Credentials JWT token (never stores tokens)."""

    model_config = ConfigDict(extra="forbid")

    request_target: str
    http_status: int
    token_type: str
    jwt_parts: int
    is_jwt: bool
    scopes: list[str] = Field(default_factory=list)
    issued_at_utc: datetime
    instance_url: str | None = None


class AtlasSession(BaseModel):
    """Metadata for a live Salesforce Agent API session lifecycle."""

    model_config = ConfigDict(extra="forbid")

    session_id: str
    external_session_key: str
    agent_id: str
    request_target: str
    http_status: int
    welcome_message: str | None = None
    started_at_utc: datetime
    ended_at_utc: datetime | None = None
    end_http_status: int | None = None
    end_reason: str | None = None


class AtlasReply(BaseModel):
    """Single message response from the live Salesforce Atlas reasoning engine."""

    model_config = ConfigDict(extra="forbid")

    session_id: str
    sequence_id: int
    request_target: str
    http_status: int
    plan_id: str | None = None
    message_type: str | None = None
    text: str
    latency_ms: float
    received_at_utc: datetime


class GeminiTurnResult(BaseModel):
    """Single Interactions API response from Google Gemini."""

    model_config = ConfigDict(extra="forbid")

    model: str
    interaction_id: str
    previous_interaction_id: str | None = None
    status: str | None = None
    text: str
    latency_ms: float
    created_at_utc: datetime


class CalibrationTurn(BaseModel):
    """One cooperative calibration turn pairing an optional Gemini step with an Atlas reply."""

    model_config = ConfigDict(extra="forbid")

    turn_number: int
    sequence_id: int
    prompt_sent_to_atlas: str
    gemini_turn: GeminiTurnResult | None = None
    atlas_reply: AtlasReply


class CalibrationTranscript(BaseModel):
    """Redacted, JSON-serializable record of a cooperative calibration run."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    started_at_utc: datetime
    completed_at_utc: datetime
    org_alias: str
    sf_instance_url: str
    sf_agent_id: str
    gemini_model: str
    initial_prompt: str
    oauth: OAuthTokenInfo
    session: AtlasSession
    turns: list[CalibrationTurn] = Field(default_factory=list)
    status: Literal["completed", "failed"] = "completed"
    error: str | None = None

    def to_redacted_json(self, indent: int = 2, secrets: Iterable[str] = ()) -> str:
        """Serialize transcript to JSON with defense-in-depth token and secret redaction."""
        raw_json = self.model_dump_json(indent=indent)
        return redact_sensitive_text(raw_json, secrets=secrets)

"""Live Salesforce Connect REST API client for the Atlas reasoning engine."""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import requests

from afc_bridge.config import AFCConfig
from afc_bridge.models import AtlasReply, AtlasSession, OAuthTokenInfo, redact_sensitive_text


class AtlasClientError(RuntimeError):
    """Base error raised by AtlasClient (always redacted)."""


class AtlasAuthenticationError(AtlasClientError):
    """Raised when Salesforce ECA OAuth Client Credentials JWT issuance fails."""


class AtlasAPIError(AtlasClientError):
    """Raised when a Salesforce Agent API session or message call fails."""


class AtlasClient:
    """Implements the verified 4-step Salesforce Agent API (SFAP) Connect REST flow."""

    def __init__(
        self,
        config: AFCConfig,
        *,
        http_session: requests.Session | None = None,
    ) -> None:
        self._config = config
        self._http = http_session if http_session is not None else requests.Session()
        self._owns_http = http_session is None
        self._access_token: str | None = None
        self._last_oauth_info: OAuthTokenInfo | None = None

    @property
    def is_authenticated(self) -> bool:
        """Return True if a validated JWT access token is currently held in memory."""
        return self._access_token is not None

    @property
    def last_oauth_info(self) -> OAuthTokenInfo | None:
        """Return the most recent redacted OAuthTokenInfo metadata, if authenticated."""
        return self._last_oauth_info

    def __repr__(self) -> str:
        return (
            f"AtlasClient(org_alias={self._config.salesforce_org_alias!r}, "
            f"agent_id={self._config.sf_agent_id!r}, "
            f"authenticated={self.is_authenticated})"
        )

    def __enter__(self) -> AtlasClient:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Clear in-memory token state and close owned HTTP session."""
        self._access_token = None
        if self._owns_http:
            self._http.close()

    def _secrets(self) -> tuple[str, ...]:
        items = list(self._config.secret_values())
        if self._access_token:
            items.append(self._access_token)
        return tuple(items)

    def active_secrets(self) -> tuple[str, ...]:
        """Return configured secrets plus any currently held in-memory access token."""
        return self._secrets()

    def _redact(self, text: str) -> str:
        return redact_sensitive_text(text, secrets=self._secrets())

    def _safe_error_detail(self, response: requests.Response) -> str:
        """Extract a concise, redacted error summary from an HTTP error response."""
        content_type = response.headers.get("content-type", "").lower()
        if "json" in content_type:
            try:
                body = response.json()
            except ValueError:
                body = None
            if isinstance(body, dict):
                parts = []
                for key in ("error", "error_description", "errorCode", "message"):
                    val = body.get(key)
                    if val:
                        parts.append(f"{key}={val}")
                if parts:
                    return self._redact("; ".join(parts))
            elif isinstance(body, list) and body and isinstance(body[0], dict):
                first = body[0]
                parts = [
                    f"{k}={first[k]}"
                    for k in ("errorCode", "message")
                    if first.get(k)
                ]
                if parts:
                    return self._redact("; ".join(parts))
        raw_text = (response.text or "").strip()
        if not raw_text:
            return "empty response body"
        return self._redact(raw_text)[:240]

    def _auth_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        if not self._access_token:
            self.authenticate()
        assert self._access_token is not None
        headers = {
            "Authorization": f"Bearer {self._access_token}",
            "Accept": "application/json",
        }
        if extra:
            headers.update(extra)
        return headers

    def authenticate(self) -> OAuthTokenInfo:
        """Step 1: Obtain and verify a 3-part JWT Bearer token via Client Credentials flow."""
        target = f"{self._config.sf_instance_url}/services/oauth2/token"
        form_data = {
            "grant_type": "client_credentials",
            "client_id": self._config.sf_client_id.get_secret_value(),
            "client_secret": self._config.sf_client_secret.get_secret_value(),
        }
        try:
            response = self._http.post(
                target,
                data=form_data,
                timeout=self._config.request_timeout_seconds,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise AtlasAuthenticationError(
                f"OAuth token request to {target} failed: {self._redact(str(exc))}"
            ) from None

        if response.status_code != 200:
            detail = self._safe_error_detail(response)
            raise AtlasAuthenticationError(
                f"OAuth token request to {target} failed with HTTP {response.status_code}: {detail}"
            )

        try:
            payload = response.json()
        except ValueError:
            raise AtlasAuthenticationError(
                f"OAuth token endpoint {target} returned non-JSON body with HTTP 200"
            ) from None

        if not isinstance(payload, dict):
            raise AtlasAuthenticationError(
                f"OAuth token endpoint {target} returned unexpected JSON payload type"
            )

        token_type = str(payload.get("token_type") or "")
        access_token = str(payload.get("access_token") or "")
        raw_scope = str(payload.get("scope") or "").strip()
        scopes = raw_scope.split() if raw_scope else []
        instance_url = payload.get("instance_url")

        if token_type.lower() != "bearer" or not access_token:
            raise AtlasAuthenticationError(
                f"OAuth response from {target} missing valid Bearer token "
                f"(token_type={token_type!r})"
            )

        jwt_segments = access_token.split(".")
        jwt_parts = len(jwt_segments)
        is_jwt = jwt_parts == 3 and all(bool(seg) for seg in jwt_segments)
        if not is_jwt:
            self._access_token = None
            raise AtlasAuthenticationError(
                f"OAuth endpoint {target} returned a non-JWT/opaque access token "
                f"(jwt_parts={jwt_parts}, expected 3). The stateless SFAP Agent API gateway "
                "rejects opaque tokens with HTTP 404. Verify ExtlClntAppGlobalOauthSettings "
                f"has isNamedUserJwtEnabled=true on org '{self._config.salesforce_org_alias}'."
            )

        self._access_token = access_token
        info = OAuthTokenInfo(
            request_target=target,
            http_status=response.status_code,
            token_type=token_type,
            jwt_parts=jwt_parts,
            is_jwt=True,
            scopes=scopes,
            issued_at_utc=datetime.now(timezone.utc),
            instance_url=str(instance_url) if instance_url else None,
        )
        self._last_oauth_info = info
        return info

    def start_session(self, external_session_key: str | None = None) -> AtlasSession:
        """Step 2: Start a live Agent API session for the configured BotDefinition."""
        session_key = external_session_key or str(uuid.uuid4())
        target = (
            f"{self._config.sf_api_base_url}/einstein/ai-agent/v1/agents/"
            f"{self._config.sf_agent_id}/sessions"
        )
        body = {
            "externalSessionKey": session_key,
            "instanceConfig": {"endpoint": self._config.sf_instance_url},
            "streamingCapabilities": {"chunkTypes": ["Text"]},
            "variables": [],
            "bypassUser": True,
        }
        headers = self._auth_headers({"Content-Type": "application/json"})

        try:
            response = self._http.post(
                target,
                json=body,
                headers=headers,
                timeout=self._config.request_timeout_seconds,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise AtlasAPIError(
                f"Start session request to {target} failed: {self._redact(str(exc))}"
            ) from None

        if response.status_code not in (200, 201):
            detail = self._safe_error_detail(response)
            hint = ""
            if response.status_code == 404:
                hint = (
                    " (verify SF_AGENT_ID is active and OAuth JWT issuance "
                    "isNamedUserJwtEnabled=true)"
                )
            raise AtlasAPIError(
                f"Start session request to {target} failed with HTTP "
                f"{response.status_code}: {detail}{hint}"
            )

        try:
            data = response.json()
        except ValueError:
            raise AtlasAPIError(
                f"Start session endpoint {target} returned non-JSON payload"
            ) from None

        if not isinstance(data, dict) or not data.get("sessionId"):
            raise AtlasAPIError(
                f"Start session response from {target} missing required 'sessionId' field"
            )

        welcome_message = _extract_text_from_messages(data.get("messages"))
        return AtlasSession(
            session_id=str(data["sessionId"]),
            external_session_key=session_key,
            agent_id=self._config.sf_agent_id,
            request_target=target,
            http_status=response.status_code,
            welcome_message=welcome_message or None,
            started_at_utc=datetime.now(timezone.utc),
        )

    def send_message(self, session_id: str, text: str, sequence_id: int) -> AtlasReply:
        """Step 3: Send a synchronous Text turn to an active Atlas session."""
        if not session_id or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")
        if not text or not text.strip():
            raise ValueError("text must be a non-empty string")
        if sequence_id < 1:
            raise ValueError("sequence_id must be >= 1")

        quoted_session_id = quote(session_id.strip(), safe="")
        target = (
            f"{self._config.sf_api_base_url}/einstein/ai-agent/v1/sessions/"
            f"{quoted_session_id}/messages"
        )
        body = {
            "message": {
                "sequenceId": sequence_id,
                "type": "Text",
                "text": text,
            }
        }
        headers = self._auth_headers({"Content-Type": "application/json"})

        started = time.perf_counter()
        try:
            response = self._http.post(
                target,
                json=body,
                headers=headers,
                timeout=self._config.request_timeout_seconds,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise AtlasAPIError(
                f"Send message request to {target} failed: {self._redact(str(exc))}"
            ) from None
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)

        if response.status_code != 200:
            detail = self._safe_error_detail(response)
            raise AtlasAPIError(
                f"Send message request to {target} failed with HTTP "
                f"{response.status_code}: {detail}"
            )

        try:
            data = response.json()
        except ValueError:
            raise AtlasAPIError(
                f"Send message endpoint {target} returned non-JSON payload"
            ) from None

        if not isinstance(data, dict):
            raise AtlasAPIError(
                f"Send message endpoint {target} returned unexpected JSON payload type"
            )

        messages = data.get("messages")
        reply_text = _extract_text_from_messages(messages)
        plan_id, message_type = _extract_message_metadata(data, messages)

        return AtlasReply(
            session_id=session_id,
            sequence_id=sequence_id,
            request_target=target,
            http_status=response.status_code,
            plan_id=plan_id,
            message_type=message_type,
            text=reply_text,
            latency_ms=latency_ms,
            received_at_utc=datetime.now(timezone.utc),
        )

    def end_session(self, session_id: str, reason: str = "UserRequest") -> int:
        """Step 4: Terminate an active Agent API session cleanly."""
        if not session_id or not session_id.strip():
            raise ValueError("session_id must be a non-empty string")
        quoted_session_id = quote(session_id.strip(), safe="")
        target = (
            f"{self._config.sf_api_base_url}/einstein/ai-agent/v1/sessions/{quoted_session_id}"
        )
        headers = self._auth_headers({"x-session-end-reason": reason})

        try:
            response = self._http.delete(
                target,
                headers=headers,
                timeout=self._config.request_timeout_seconds,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise AtlasAPIError(
                f"End session request to {target} failed: {self._redact(str(exc))}"
            ) from None

        if response.status_code not in (200, 204):
            detail = self._safe_error_detail(response)
            raise AtlasAPIError(
                f"End session request to {target} failed with HTTP "
                f"{response.status_code}: {detail}"
            )

        return response.status_code

    @contextmanager
    def session(
        self,
        external_session_key: str | None = None,
        *,
        end_reason: str = "UserRequest",
    ) -> Iterator[AtlasSession]:
        """Context manager guaranteeing Atlas session teardown even if a turn raises."""
        atlas_session = self.start_session(external_session_key=external_session_key)
        body_exc: BaseException | None = None
        try:
            yield atlas_session
        except BaseException as exc:
            body_exc = exc
            raise
        finally:
            try:
                end_status = self.end_session(atlas_session.session_id, reason=end_reason)
                atlas_session.end_http_status = end_status
                atlas_session.end_reason = end_reason
                atlas_session.ended_at_utc = datetime.now(timezone.utc)
            except Exception:
                if body_exc is None:
                    raise


def _extract_text_from_messages(messages: Any) -> str:
    """Concatenate text fields across an Agent API `messages` payload."""
    if not isinstance(messages, list):
        return ""
    chunks: list[str] = []
    for item in messages:
        if not isinstance(item, dict):
            continue
        text = item.get("message")
        if text is None:
            text = item.get("text")
        if isinstance(text, str) and text.strip():
            chunks.append(text.strip())
    return "\n".join(chunks)


def _extract_message_metadata(
    data: dict[str, Any],
    messages: Any,
) -> tuple[str | None, str | None]:
    """Extract `planId` and `type` from message items or top-level response fields."""
    plan_id: str | None = None
    message_type: str | None = None

    if isinstance(messages, list):
        for item in messages:
            if not isinstance(item, dict):
                continue
            if plan_id is None and item.get("planId"):
                plan_id = str(item["planId"])
            if message_type is None and item.get("type"):
                message_type = str(item["type"])

    if plan_id is None and data.get("planId"):
        plan_id = str(data["planId"])
    if message_type is None and data.get("type"):
        message_type = str(data["type"])

    return plan_id, message_type

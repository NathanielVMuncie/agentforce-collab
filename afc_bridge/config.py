"""Pydantic v2 configuration loader and guardrails for Agentforce-Collab."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationInfo, field_validator

DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen"
DEFAULT_SF_API_BASE_URL = "https://api.salesforce.com"
DEFAULT_REQUEST_TIMEOUT_SECONDS = 30.0

AUTHORIZED_ORG_ALIAS = "agentforce-collab"
AUTHORIZED_SF_INSTANCE_HOST = "orgfarm-114b1a0f09-dev-ed.develop.my.salesforce.com"
FORBIDDEN_ORG_ALIASES = frozenset({"celeste-dev", "coral-cloud"})

REQUIRED_ENV_KEYS: tuple[str, ...] = (
    "GEMINI_API_KEY",
    "SALESFORCE_ORG_ALIAS",
    "SF_INSTANCE_URL",
    "SF_AGENT_ID",
    "SF_CLIENT_ID",
    "SF_CLIENT_SECRET",
)

_PLACEHOLDER_LITERALS = frozenset({"CHANGE_ME", "REPLACE_ME", "TODO", "NONE", "NULL"})
_DEPRECATED_MODEL_RE = re.compile(
    r"^(?:models/)?(?:gemini-(?:1\.0|1\.5|2\.0|2\.5)(?:[-.]|$)|gemini-pro(?:[-.]|$))",
    re.IGNORECASE,
)


def _is_placeholder(value: str) -> bool:
    """Return True if a value is empty or looks like an unreplaced template placeholder."""
    stripped = value.strip()
    if not stripped:
        return True
    if stripped.startswith("<") and stripped.endswith(">"):
        return True
    if stripped.upper() in _PLACEHOLDER_LITERALS:
        return True
    return False


def _validate_https_url(value: Any, field_name: str) -> str:
    """Validate an HTTPS URL, rejecting duplicated schemes and normalizing trailing slashes."""
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string URL")
    cleaned = value.strip()
    if _is_placeholder(cleaned):
        raise ValueError(f"{field_name} is missing or contains a placeholder value")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError(f"{field_name} must not contain whitespace")
    if cleaned.count("://") != 1:
        raise ValueError(
            f"{field_name} contains a malformed or duplicated URL scheme "
            "(expected a single 'https://' prefix)"
        )
    parts = urlsplit(cleaned)
    if parts.scheme.lower() != "https" or not parts.netloc or not parts.hostname:
        raise ValueError(f"{field_name} must be a valid https:// URL with a hostname")
    if parts.username is not None or parts.password is not None:
        raise ValueError(f"{field_name} must not include userinfo credentials")
    if "http://" in parts.netloc.lower() or "https://" in parts.netloc.lower():
        raise ValueError(f"{field_name} contains a duplicated URL scheme in hostname")
    if parts.query or parts.fragment:
        raise ValueError(f"{field_name} must not include query parameters or fragments")
    return cleaned.rstrip("/")


def validate_gemini_model_name(model: Any) -> str:
    """Validate a Gemini model identifier, blocking deprecated legacy generations."""
    if not isinstance(model, str):
        raise ValueError("gemini_model must be a string")
    cleaned = model.strip()
    if _is_placeholder(cleaned):
        raise ValueError("gemini_model is missing or contains a placeholder value")
    if _DEPRECATED_MODEL_RE.match(cleaned):
        raise ValueError(
            f"Deprecated Gemini model '{cleaned}' is blocked. "
            f"Use a current Gemini 4 / 3.5 model (default: '{DEFAULT_GEMINI_MODEL}')."
        )
    return cleaned


class AFCConfig(BaseModel):
    """Validated runtime settings for the AFC Gemini-Atlas cooperative bridge."""

    model_config = ConfigDict(extra="ignore", frozen=True, hide_input_in_errors=True)

    gemini_api_key: SecretStr = Field(..., description="Free-tier Google Gemini API key.")
    salesforce_org_alias: str = Field(..., description="Authorized Salesforce CLI org alias.")
    sf_instance_url: str = Field(..., description="Salesforce My Domain HTTPS instance URL.")
    sf_agent_id: str = Field(..., description="Target Agentforce BotDefinition Id (0Xx...).")
    sf_client_id: SecretStr = Field(..., description="ECA OAuth Consumer Key.")
    sf_client_secret: SecretStr = Field(..., description="ECA OAuth Consumer Secret.")
    gemini_model: str = Field(default=DEFAULT_GEMINI_MODEL, description="Gemini Interactions API model.")
    sf_api_base_url: str = Field(
        default=DEFAULT_SF_API_BASE_URL,
        description="Salesforce Agent API edge gateway base URL.",
    )
    request_timeout_seconds: float = Field(
        default=DEFAULT_REQUEST_TIMEOUT_SECONDS,
        gt=0.0,
        le=300.0,
        description="HTTP request timeout in seconds.",
    )

    @field_validator("gemini_api_key", "sf_client_id", "sf_client_secret", mode="before")
    @classmethod
    def _validate_secret_field(cls, value: Any, info: ValidationInfo) -> str:
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        if not isinstance(raw, str):
            raise ValueError(f"{info.field_name} is required and must be a non-empty string")
        cleaned = raw.strip()
        if _is_placeholder(cleaned):
            raise ValueError(f"{info.field_name} is missing or contains a placeholder value")
        return cleaned

    @field_validator("salesforce_org_alias", mode="before")
    @classmethod
    def _validate_org_alias(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("salesforce_org_alias must be a string")
        cleaned = value.strip()
        if _is_placeholder(cleaned):
            raise ValueError("salesforce_org_alias is missing or contains a placeholder value")
        lowered = cleaned.lower()
        if lowered in FORBIDDEN_ORG_ALIASES:
            raise ValueError(
                f"Org-isolation guard rejected forbidden/out-of-scope org alias '{cleaned}'. "
                f"AFC is restricted exclusively to '{AUTHORIZED_ORG_ALIAS}'."
            )
        if lowered != AUTHORIZED_ORG_ALIAS:
            raise ValueError(
                f"Org-isolation guard rejected unauthorized org alias '{cleaned}'. "
                f"AFC is restricted exclusively to '{AUTHORIZED_ORG_ALIAS}'."
            )
        return cleaned

    @field_validator("sf_instance_url", mode="before")
    @classmethod
    def _validate_sf_instance_url(cls, value: Any) -> str:
        cleaned = _validate_https_url(value, "sf_instance_url")
        hostname = (urlsplit(cleaned).hostname or "").lower()
        if hostname != AUTHORIZED_SF_INSTANCE_HOST:
            raise ValueError(
                f"Org-isolation guard rejected unauthorized Salesforce instance host '{hostname}'. "
                f"AFC is restricted exclusively to '{AUTHORIZED_SF_INSTANCE_HOST}'."
            )
        return cleaned

    @field_validator("sf_api_base_url", mode="before")
    @classmethod
    def _validate_sf_api_base_url(cls, value: Any) -> str:
        cleaned = _validate_https_url(value, "sf_api_base_url")
        hostname = (urlsplit(cleaned).hostname or "").lower()
        if hostname != "salesforce.com" and not hostname.endswith(".salesforce.com"):
            raise ValueError(
                f"SSRF guard rejected non-Salesforce API host '{hostname}'. "
                "sf_api_base_url must target 'salesforce.com' or a '*.salesforce.com' subdomain."
            )
        return cleaned

    @field_validator("sf_agent_id", mode="before")
    @classmethod
    def _validate_sf_agent_id(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("sf_agent_id must be a string")
        cleaned = value.strip()
        if _is_placeholder(cleaned):
            raise ValueError("sf_agent_id is missing or contains a placeholder value")
        if not cleaned.startswith("0Xx") or len(cleaned) not in (15, 18) or not cleaned.isalnum():
            raise ValueError(
                "sf_agent_id must be a valid 15- or 18-character Salesforce BotDefinition Id "
                "starting with '0Xx'"
            )
        return cleaned

    @field_validator("gemini_model", mode="before")
    @classmethod
    def _validate_gemini_model(cls, value: Any) -> str:
        return validate_gemini_model_name(value)

    def with_model(self, model: str) -> AFCConfig:
        """Return a copy of this configuration with a validated Gemini model override."""
        validated = validate_gemini_model_name(model)
        return self.model_copy(update={"gemini_model": validated})

    def secret_values(self) -> tuple[str, ...]:
        """Return raw secret strings strictly for internal redaction scrubbing."""
        return (
            self.gemini_api_key.get_secret_value(),
            self.sf_client_id.get_secret_value(),
            self.sf_client_secret.get_secret_value(),
        )

    def redacted_summary(self) -> dict[str, Any]:
        """Return a safe, redacted diagnostic mapping containing zero secret values."""
        return {
            "SALESFORCE_ORG_ALIAS": self.salesforce_org_alias,
            "SF_INSTANCE_URL": self.sf_instance_url,
            "SF_AGENT_ID": self.sf_agent_id,
            "SF_API_BASE_URL": self.sf_api_base_url,
            "GEMINI_MODEL": self.gemini_model,
            "REQUEST_TIMEOUT_SECONDS": self.request_timeout_seconds,
            "GEMINI_API_KEY": f"set (len={len(self.gemini_api_key.get_secret_value())})",
            "SF_CLIENT_ID": f"set (len={len(self.sf_client_id.get_secret_value())})",
            "SF_CLIENT_SECRET": f"set (len={len(self.sf_client_secret.get_secret_value())})",
        }


def load_config(
    env_file: Path | str | None = ".env",
    environ: Mapping[str, str] | None = None,
) -> AFCConfig:
    """Load and validate AFCConfig from an optional `.env` file overlaid with process env.

    Process environment variables take precedence over `.env` entries when non-empty.
    Pass `env_file=None` and an explicit `environ` mapping for isolated unit tests.
    """
    merged: dict[str, str] = {}

    if env_file is not None:
        env_path = Path(env_file)
        if env_path.is_file():
            file_values = dotenv_values(env_path)
            for key, val in file_values.items():
                if val is not None:
                    merged[key] = val

    source_env = os.environ if environ is None else environ
    for key, val in source_env.items():
        if val is not None and val.strip() != "":
            merged[key] = val

    payload: dict[str, Any] = {
        "gemini_api_key": merged.get("GEMINI_API_KEY", ""),
        "salesforce_org_alias": merged.get("SALESFORCE_ORG_ALIAS", ""),
        "sf_instance_url": merged.get("SF_INSTANCE_URL", ""),
        "sf_agent_id": merged.get("SF_AGENT_ID", ""),
        "sf_client_id": merged.get("SF_CLIENT_ID", ""),
        "sf_client_secret": merged.get("SF_CLIENT_SECRET", ""),
    }

    optional_map = {
        "GEMINI_MODEL": "gemini_model",
        "SF_API_BASE_URL": "sf_api_base_url",
        "REQUEST_TIMEOUT_SECONDS": "request_timeout_seconds",
    }
    for env_key, field_name in optional_map.items():
        raw_val = merged.get(env_key)
        if raw_val is not None and raw_val.strip() != "":
            payload[field_name] = raw_val.strip()

    return AFCConfig.model_validate(payload)

"""Pydantic v2 configuration loader and guardrails for Agentforce-Collab."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dotenv import dotenv_values
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)

DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen"
DEFAULT_SF_API_BASE_URL = "https://api.salesforce.com"
DEFAULT_ALLOWED_SF_API_HOSTS: tuple[str, ...] = ("api.salesforce.com",)
DEFAULT_REQUEST_TIMEOUT_SECONDS = 30.0

REQUIRED_ENV_KEYS: tuple[str, ...] = (
    "GEMINI_API_KEY",
    "SALESFORCE_ORG_ALIAS",
    "SF_INSTANCE_URL",
    "SF_AGENT_ID",
    "SF_CLIENT_ID",
    "SF_CLIENT_SECRET",
)

_PLACEHOLDER_LITERALS = frozenset({"CHANGE_ME", "REPLACE_ME", "TODO", "NONE", "NULL"})
_ALLOWED_GEMINI_MODEL_RE = re.compile(
    r"^(?:models/)?gemini-(?:3\.5|[4-9](?:\.\d+)?)-[a-z0-9-]+\Z"
)
_HOSTNAME_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*\Z"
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


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _validate_hostname(raw: str, field_name: str) -> str:
    host = raw.strip().lower()
    if not host or not _HOSTNAME_RE.fullmatch(host):
        raise ValueError(f"{field_name} contains an invalid hostname: {raw!r}")
    return host


def _is_salesforce_instance_host(hostname: str) -> bool:
    """Return True if hostname is a valid *.my.salesforce.com or *.salesforce.com tenant host."""
    return (
        hostname.endswith(".my.salesforce.com") or hostname.endswith(".salesforce.com")
    ) and not hostname.startswith(".") and len(hostname) > len(".salesforce.com")


def _is_salesforce_api_host(hostname: str) -> bool:
    """Return True if hostname is salesforce.com or a *.salesforce.com subdomain."""
    return hostname == "salesforce.com" or (
        hostname.endswith(".salesforce.com")
        and not hostname.startswith(".")
        and len(hostname) > len(".salesforce.com")
    )


def _parse_policy_items(value: Any, field_name: str) -> tuple[str, ...]:
    """Parse a comma-separated string or iterable of strings into a normalized tuple."""
    if value is None:
        return ()
    if isinstance(value, str):
        raw_items = [item.strip() for item in value.split(",")]
    elif isinstance(value, (list, tuple, set, frozenset)):
        raw_items = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError(f"{field_name} entries must be strings")
            raw_items.append(item.strip())
    else:
        raise ValueError(f"{field_name} must be a comma-separated string or iterable of strings")

    cleaned: list[str] = []
    for item in raw_items:
        if not item:
            continue
        if _has_control_chars(item) or any(ch.isspace() for ch in item):
            raise ValueError(f"{field_name} entry must not contain whitespace or control characters")
        lowered = item.lower()
        if lowered not in cleaned:
            cleaned.append(lowered)
    return tuple(cleaned)


def _validate_https_url(value: Any, field_name: str) -> str:
    """Validate an HTTPS origin URL, rejecting non-443 ports, paths, userinfo, and query/fragment."""
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string URL")
    if _has_control_chars(value):
        raise ValueError(f"{field_name} must not contain control characters")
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
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"{field_name} contains an invalid port: {exc}") from None
    if port is not None and port != 443:
        raise ValueError(f"{field_name} must not specify a non-443 port (got :{port})")
    if parts.path not in ("", "/"):
        raise ValueError(f"{field_name} must not include a URL path (got {parts.path!r})")
    if parts.query or parts.fragment:
        raise ValueError(f"{field_name} must not include query parameters or fragments")
    return cleaned.rstrip("/")


def validate_gemini_model_name(model: Any) -> str:
    """Validate a Gemini model identifier against the Gemini 3.5 / 4+ allowlist."""
    if not isinstance(model, str):
        raise ValueError("gemini_model must be a string")
    if _has_control_chars(model) or any(ch.isspace() for ch in model):
        raise ValueError("gemini_model must not contain whitespace or control characters")
    if _is_placeholder(model):
        raise ValueError("gemini_model is missing or contains a placeholder value")
    if not _ALLOWED_GEMINI_MODEL_RE.fullmatch(model):
        raise ValueError(
            f"Unsupported or deprecated Gemini model '{model}' is blocked. "
            f"Use a current Gemini 4 / 3.5 model matching the allowlist "
            f"(default: '{DEFAULT_GEMINI_MODEL}')."
        )
    return model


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
    allowed_org_aliases: tuple[str, ...] = Field(
        default=(),
        description="Optional allowlist of authorized Salesforce CLI org aliases (AFC_ALLOWED_ORG_ALIASES).",
    )
    forbidden_org_aliases: tuple[str, ...] = Field(
        default=(),
        description="Optional blocklist of forbidden Salesforce CLI org aliases (AFC_FORBIDDEN_ORG_ALIASES).",
    )
    allowed_sf_hosts: tuple[str, ...] = Field(
        default=(),
        description="Optional allowlist of authorized Salesforce instance hostnames (AFC_ALLOWED_SF_HOSTS).",
    )
    allowed_sf_api_hosts: tuple[str, ...] = Field(
        default=DEFAULT_ALLOWED_SF_API_HOSTS,
        description="Allowlist of Salesforce Agent API gateway hostnames (AFC_ALLOWED_SF_API_HOSTS).",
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
        if _has_control_chars(value):
            raise ValueError("salesforce_org_alias must not contain control characters")
        cleaned = value.strip()
        if _is_placeholder(cleaned):
            raise ValueError("salesforce_org_alias is missing or contains a placeholder value")
        if any(ch.isspace() for ch in cleaned):
            raise ValueError("salesforce_org_alias must not contain whitespace")
        return cleaned

    @field_validator("sf_instance_url", mode="before")
    @classmethod
    def _validate_sf_instance_url(cls, value: Any) -> str:
        cleaned = _validate_https_url(value, "sf_instance_url")
        hostname = _validate_hostname(urlsplit(cleaned).hostname or "", "sf_instance_url")
        if not _is_salesforce_instance_host(hostname):
            raise ValueError(
                f"SSRF/org-isolation guard rejected non-Salesforce instance host '{hostname}'. "
                "sf_instance_url must target a '*.my.salesforce.com' or '*.salesforce.com' host."
            )
        return cleaned

    @field_validator("sf_api_base_url", mode="before")
    @classmethod
    def _validate_sf_api_base_url(cls, value: Any) -> str:
        cleaned = _validate_https_url(value, "sf_api_base_url")
        hostname = _validate_hostname(urlsplit(cleaned).hostname or "", "sf_api_base_url")
        if not _is_salesforce_api_host(hostname):
            raise ValueError(
                f"SSRF guard rejected non-Salesforce API host '{hostname}'. "
                "sf_api_base_url must target 'salesforce.com' or a '*.salesforce.com' subdomain."
            )
        return cleaned

    @field_validator("allowed_org_aliases", "forbidden_org_aliases", mode="before")
    @classmethod
    def _validate_org_alias_policy(cls, value: Any, info: ValidationInfo) -> tuple[str, ...]:
        return _parse_policy_items(value, info.field_name or "org_alias_policy")

    @field_validator("allowed_sf_hosts", mode="before")
    @classmethod
    def _validate_allowed_sf_hosts(cls, value: Any) -> tuple[str, ...]:
        hosts = _parse_policy_items(value, "allowed_sf_hosts")
        validated: list[str] = []
        for host in hosts:
            norm = _validate_hostname(host, "allowed_sf_hosts")
            if not _is_salesforce_instance_host(norm):
                raise ValueError(
                    f"allowed_sf_hosts entry '{host}' must target '*.my.salesforce.com' "
                    "or '*.salesforce.com'"
                )
            validated.append(norm)
        return tuple(validated)

    @field_validator("allowed_sf_api_hosts", mode="before")
    @classmethod
    def _validate_allowed_sf_api_hosts(cls, value: Any) -> tuple[str, ...]:
        hosts = _parse_policy_items(value, "allowed_sf_api_hosts")
        if not hosts:
            return DEFAULT_ALLOWED_SF_API_HOSTS
        validated: list[str] = []
        for host in hosts:
            norm = _validate_hostname(host, "allowed_sf_api_hosts")
            if not _is_salesforce_api_host(norm):
                raise ValueError(
                    f"allowed_sf_api_hosts entry '{host}' must target 'salesforce.com' "
                    "or a '*.salesforce.com' subdomain"
                )
            validated.append(norm)
        return tuple(validated)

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

    @model_validator(mode="after")
    def _enforce_policy_guards(self) -> AFCConfig:
        alias_lower = self.salesforce_org_alias.lower()
        if alias_lower in self.forbidden_org_aliases:
            raise ValueError(
                f"Org-isolation guard rejected forbidden org alias '{self.salesforce_org_alias}'."
            )
        if self.allowed_org_aliases and alias_lower not in self.allowed_org_aliases:
            raise ValueError(
                f"Org-isolation guard rejected unauthorized org alias '{self.salesforce_org_alias}'. "
                f"Allowed aliases: {list(self.allowed_org_aliases)}."
            )

        instance_host = (urlsplit(self.sf_instance_url).hostname or "").lower()
        if self.allowed_sf_hosts and instance_host not in self.allowed_sf_hosts:
            raise ValueError(
                f"Org-isolation guard rejected unauthorized Salesforce instance host "
                f"'{instance_host}'. Allowed hosts: {list(self.allowed_sf_hosts)}."
            )

        api_host = (urlsplit(self.sf_api_base_url).hostname or "").lower()
        if api_host not in self.allowed_sf_api_hosts:
            raise ValueError(
                f"SSRF guard rejected unauthorized Salesforce API gateway host '{api_host}'. "
                f"Allowed API hosts: {list(self.allowed_sf_api_hosts)}."
            )
        return self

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
        summary: dict[str, Any] = {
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
        if self.allowed_org_aliases:
            summary["AFC_ALLOWED_ORG_ALIASES"] = ",".join(self.allowed_org_aliases)
        if self.forbidden_org_aliases:
            summary["AFC_FORBIDDEN_ORG_ALIASES"] = ",".join(self.forbidden_org_aliases)
        if self.allowed_sf_hosts:
            summary["AFC_ALLOWED_SF_HOSTS"] = ",".join(self.allowed_sf_hosts)
        if self.allowed_sf_api_hosts != DEFAULT_ALLOWED_SF_API_HOSTS:
            summary["AFC_ALLOWED_SF_API_HOSTS"] = ",".join(self.allowed_sf_api_hosts)
        return summary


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
        "AFC_ALLOWED_ORG_ALIASES": "allowed_org_aliases",
        "AFC_FORBIDDEN_ORG_ALIASES": "forbidden_org_aliases",
        "AFC_ALLOWED_SF_HOSTS": "allowed_sf_hosts",
        "AFC_ALLOWED_SF_API_HOSTS": "allowed_sf_api_hosts",
    }
    for env_key, field_name in optional_map.items():
        raw_val = merged.get(env_key)
        if raw_val is not None and raw_val.strip() != "":
            payload[field_name] = raw_val.strip()

    return AFCConfig.model_validate(payload)

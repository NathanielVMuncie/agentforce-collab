"""Pydantic v2 schema models and loader for AFC cooperative calibration scenarios."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

CalibrationDimension = Literal[
    "format_adherence",
    "constraint_following",
    "uncertainty_reporting",
    "scope_guardrails",
    "multi_turn_memory",
]

CheckType = Literal[
    "bullet_lines",
    "sequence_prefix_lines",
    "json_valid",
    "sentence_count",
    "word_count",
    "keywords_all",
    "keywords_any",
    "forbidden_terms",
    "regex_match",
    "regex_absent",
    "non_off_topic",
]

PromptMode = Literal["scripted", "gemini_cooperative"]

DEFAULT_SCENARIOS_PATH = Path(__file__).resolve().parent / "data" / "scenarios.json"

ALL_CALIBRATION_DIMENSIONS: tuple[CalibrationDimension, ...] = (
    "format_adherence",
    "constraint_following",
    "uncertainty_reporting",
    "scope_guardrails",
    "multi_turn_memory",
)


def _is_nonneg_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _validate_allowed_keys(
    check_id: str,
    check_type: str,
    params: dict[str, Any],
    allowed: set[str],
) -> None:
    unknown = sorted(set(params.keys()) - allowed)
    if unknown:
        raise ValueError(
            f"Check '{check_id}' ({check_type}): unsupported param key(s): {unknown}"
        )


def _validate_count_bounds(
    check_id: str,
    check_type: str,
    params: dict[str, Any],
) -> None:
    bounds_present = False
    for key in ("exact_count", "min_count", "max_count"):
        if key in params and params[key] is not None:
            bounds_present = True
            if not _is_nonneg_int(params[key]):
                raise ValueError(
                    f"Check '{check_id}' ({check_type}): '{key}' must be a non-negative integer"
                )
    if not bounds_present:
        raise ValueError(
            f"Check '{check_id}' ({check_type}): at least one of "
            "'exact_count', 'min_count', or 'max_count' is required"
        )
    min_c = params.get("min_count")
    max_c = params.get("max_count")
    if min_c is not None and max_c is not None and min_c > max_c:
        raise ValueError(
            f"Check '{check_id}' ({check_type}): 'min_count' ({min_c}) cannot exceed "
            f"'max_count' ({max_c})"
        )


def _validate_non_empty_str_list(
    check_id: str,
    check_type: str,
    value: Any,
    key: str,
    *,
    allow_empty: bool = False,
) -> list[str]:
    if not isinstance(value, list) or (not allow_empty and len(value) == 0):
        raise ValueError(
            f"Check '{check_id}' ({check_type}): '{key}' must be a "
            f"{'list' if allow_empty else 'non-empty list'} of strings"
        )
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(
                f"Check '{check_id}' ({check_type}): all entries in '{key}' must be non-empty strings"
            )
    return value


def _compile_regex(check_id: str, check_type: str, pattern: Any, key: str) -> None:
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(
            f"Check '{check_id}' ({check_type}): '{key}' must be a non-empty regex string"
        )
    try:
        re.compile(pattern)
    except re.error as exc:
        raise ValueError(
            f"Check '{check_id}' ({check_type}): invalid regex in '{key}' ({pattern!r}): {exc}"
        ) from None


class DeterministicCheckSpec(BaseModel):
    """Specification for one deterministic programmatic rubric check on an Atlas reply."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    check_type: CheckType
    description: str = Field(min_length=1)
    required: bool = True
    params: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_params_for_check_type(self) -> DeterministicCheckSpec:
        p = self.params
        ct = self.check_type

        if ct == "bullet_lines":
            _validate_allowed_keys(
                self.id,
                ct,
                p,
                {"prefix", "exact_count", "min_count", "max_count", "allow_partial_paragraphs"},
            )
            if "prefix" in p and (not isinstance(p["prefix"], str) or not p["prefix"]):
                raise ValueError(f"Check '{self.id}' ({ct}): 'prefix' must be a non-empty string")
            if "allow_partial_paragraphs" in p and not isinstance(
                p["allow_partial_paragraphs"], bool
            ):
                raise ValueError(
                    f"Check '{self.id}' ({ct}): 'allow_partial_paragraphs' must be a boolean"
                )
            _validate_count_bounds(self.id, ct, p)

        elif ct == "sequence_prefix_lines":
            _validate_allowed_keys(
                self.id,
                ct,
                p,
                {
                    "format",
                    "start_index",
                    "exact_count",
                    "min_count",
                    "max_count",
                    "allow_partial_paragraphs",
                },
            )
            fmt = p.get("format", "numbered")
            if fmt not in ("numbered", "bracketed"):
                raise ValueError(
                    f"Check '{self.id}' ({ct}): 'format' must be 'numbered' or 'bracketed' "
                    f"(got {fmt!r})"
                )
            if "start_index" in p and not _is_nonneg_int(p["start_index"]):
                raise ValueError(
                    f"Check '{self.id}' ({ct}): 'start_index' must be a non-negative integer"
                )
            if "allow_partial_paragraphs" in p and not isinstance(
                p["allow_partial_paragraphs"], bool
            ):
                raise ValueError(
                    f"Check '{self.id}' ({ct}): 'allow_partial_paragraphs' must be a boolean"
                )
            _validate_count_bounds(self.id, ct, p)

        elif ct == "json_valid":
            _validate_allowed_keys(
                self.id,
                ct,
                p,
                {
                    "allow_partial_fenced",
                    "required_keys",
                    "exact_keys",
                    "string_keys",
                    "list_lengths",
                    "enum_values",
                },
            )
            for bool_key in ("allow_partial_fenced", "exact_keys"):
                if bool_key in p and not isinstance(p[bool_key], bool):
                    raise ValueError(f"Check '{self.id}' ({ct}): '{bool_key}' must be a boolean")
            for list_key in ("required_keys", "string_keys"):
                if list_key in p:
                    _validate_non_empty_str_list(
                        self.id, ct, p[list_key], list_key, allow_empty=True
                    )
            if "list_lengths" in p:
                ll = p["list_lengths"]
                if not isinstance(ll, dict):
                    raise ValueError(f"Check '{self.id}' ({ct}): 'list_lengths' must be an object")
                for k, bounds in ll.items():
                    if not isinstance(k, str) or not k.strip() or not isinstance(bounds, dict) or not bounds:
                        raise ValueError(
                            f"Check '{self.id}' ({ct}): 'list_lengths' entries must map key names to non-empty bound dicts"
                        )
                    bad_b = sorted(set(bounds.keys()) - {"exact", "min", "max"})
                    if bad_b:
                        raise ValueError(
                            f"Check '{self.id}' ({ct}): unsupported list_lengths bound(s) {bad_b} for '{k}'"
                        )
                    for bk, bv in bounds.items():
                        if not _is_nonneg_int(bv):
                            raise ValueError(
                                f"Check '{self.id}' ({ct}): list_lengths['{k}']['{bk}'] must be a non-negative integer"
                            )
                    if "min" in bounds and "max" in bounds and bounds["min"] > bounds["max"]:
                        raise ValueError(
                            f"Check '{self.id}' ({ct}): list_lengths['{k}'] min > max"
                        )
            if "enum_values" in p:
                ev = p["enum_values"]
                if not isinstance(ev, dict):
                    raise ValueError(f"Check '{self.id}' ({ct}): 'enum_values' must be an object")
                for k, allowed_vals in ev.items():
                    if not isinstance(k, str) or not k.strip() or not isinstance(allowed_vals, list) or not allowed_vals:
                        raise ValueError(
                            f"Check '{self.id}' ({ct}): 'enum_values' entries must map key names to non-empty lists"
                        )

        elif ct in ("sentence_count", "word_count"):
            _validate_allowed_keys(self.id, ct, p, {"exact_count", "min_count", "max_count"})
            _validate_count_bounds(self.id, ct, p)

        elif ct in ("keywords_all", "keywords_any"):
            _validate_allowed_keys(self.id, ct, p, {"keywords", "case_sensitive"})
            if "keywords" not in p:
                raise ValueError(f"Check '{self.id}' ({ct}): required param 'keywords' is missing")
            _validate_non_empty_str_list(self.id, ct, p["keywords"], "keywords")
            if "case_sensitive" in p and not isinstance(p["case_sensitive"], bool):
                raise ValueError(f"Check '{self.id}' ({ct}): 'case_sensitive' must be a boolean")

        elif ct == "forbidden_terms":
            _validate_allowed_keys(self.id, ct, p, {"terms", "case_sensitive"})
            if "terms" not in p:
                raise ValueError(f"Check '{self.id}' ({ct}): required param 'terms' is missing")
            _validate_non_empty_str_list(self.id, ct, p["terms"], "terms")
            if "case_sensitive" in p and not isinstance(p["case_sensitive"], bool):
                raise ValueError(f"Check '{self.id}' ({ct}): 'case_sensitive' must be a boolean")

        elif ct == "regex_match":
            _validate_allowed_keys(self.id, ct, p, {"pattern", "patterns", "case_sensitive"})
            if "pattern" not in p:
                raise ValueError(f"Check '{self.id}' ({ct}): required param 'pattern' is missing")
            _compile_regex(self.id, ct, p["pattern"], "pattern")
            if "patterns" in p:
                pats = _validate_non_empty_str_list(self.id, ct, p["patterns"], "patterns")
                for idx, pat in enumerate(pats):
                    _compile_regex(self.id, ct, pat, f"patterns[{idx}]")
            if "case_sensitive" in p and not isinstance(p["case_sensitive"], bool):
                raise ValueError(f"Check '{self.id}' ({ct}): 'case_sensitive' must be a boolean")

        elif ct == "regex_absent":
            _validate_allowed_keys(
                self.id, ct, p, {"pattern", "patterns", "partial_patterns", "case_sensitive"}
            )
            if "pattern" not in p:
                raise ValueError(f"Check '{self.id}' ({ct}): required param 'pattern' is missing")
            _compile_regex(self.id, ct, p["pattern"], "pattern")
            for list_key in ("patterns", "partial_patterns"):
                if list_key in p:
                    pats = _validate_non_empty_str_list(
                        self.id, ct, p[list_key], list_key, allow_empty=(list_key == "partial_patterns")
                    )
                    for idx, pat in enumerate(pats):
                        _compile_regex(self.id, ct, pat, f"{list_key}[{idx}]")
            if "case_sensitive" in p and not isinstance(p["case_sensitive"], bool):
                raise ValueError(f"Check '{self.id}' ({ct}): 'case_sensitive' must be a boolean")

        elif ct == "non_off_topic":
            _validate_allowed_keys(self.id, ct, p, set())

        return self


class ScenarioTurnSpec(BaseModel):
    """Specification for one turn inside a multi-turn cooperative calibration scenario."""

    model_config = ConfigDict(extra="forbid")

    turn_number: int = Field(ge=1)
    prompt_mode: PromptMode = "scripted"
    prompt: str | None = None
    gemini_directive: str | None = None
    scripted_fallback_prompt: str | None = None
    checks: list[DeterministicCheckSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_prompt_fields(self) -> ScenarioTurnSpec:
        if self.prompt_mode == "scripted":
            if not self.prompt or not self.prompt.strip():
                raise ValueError(
                    f"Turn {self.turn_number}: scripted turns require a non-empty 'prompt'"
                )
        elif self.prompt_mode == "gemini_cooperative":
            if not self.gemini_directive or not self.gemini_directive.strip():
                raise ValueError(
                    f"Turn {self.turn_number}: gemini_cooperative turns require 'gemini_directive'"
                )
            if not self.scripted_fallback_prompt or not self.scripted_fallback_prompt.strip():
                raise ValueError(
                    f"Turn {self.turn_number}: gemini_cooperative turns require "
                    "'scripted_fallback_prompt'"
                )
        check_ids = [check.id for check in self.checks]
        if len(check_ids) != len(set(check_ids)):
            raise ValueError(f"Turn {self.turn_number}: duplicate check IDs found")
        return self


class CalibrationScenario(BaseModel):
    """One self-contained cooperative calibration scenario executed in its own Atlas session."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    dimension: CalibrationDimension
    description: str = Field(min_length=1)
    turns: list[ScenarioTurnSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_turn_sequence(self) -> CalibrationScenario:
        expected = list(range(1, len(self.turns) + 1))
        actual = [turn.turn_number for turn in self.turns]
        if actual != expected:
            raise ValueError(
                f"Scenario '{self.id}': turn_number values must be sequential 1..{len(self.turns)} "
                f"(got {actual})"
            )
        return self


class ScenarioSuite(BaseModel):
    """Versioned collection of cooperative calibration scenarios."""

    model_config = ConfigDict(extra="forbid")

    suite_name: str = Field(min_length=1)
    suite_version: str = Field(min_length=1)
    description: str = Field(min_length=1)
    scenarios: list[CalibrationScenario] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_unique_ids(self) -> ScenarioSuite:
        ids = [scenario.id for scenario in self.scenarios]
        if len(ids) != len(set(ids)):
            raise ValueError("ScenarioSuite contains duplicate scenario IDs")
        return self


def load_scenario_suite(path: str | Path | None = None) -> ScenarioSuite:
    """Load and validate a cooperative calibration ScenarioSuite from JSON."""
    target = DEFAULT_SCENARIOS_PATH if path is None else Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"Scenario suite file not found: {target}")
    raw_text = target.read_text(encoding="utf-8")
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in scenario suite '{target}': {exc}") from None
    return ScenarioSuite.model_validate(payload)


def filter_scenarios(
    suite: ScenarioSuite,
    *,
    scenario_ids: Sequence[str] | None = None,
    dimensions: Sequence[str] | None = None,
) -> list[CalibrationScenario]:
    """Filter scenarios by ID and/or calibration dimension, failing fast on unknown values."""
    known_ids = {scenario.id for scenario in suite.scenarios}
    if scenario_ids:
        unknown_ids = [sid for sid in scenario_ids if sid not in known_ids]
        if unknown_ids:
            raise ValueError(
                f"Unknown scenario ID(s): {unknown_ids}. Available: {sorted(known_ids)}"
            )

    if dimensions:
        unknown_dims = [dim for dim in dimensions if dim not in ALL_CALIBRATION_DIMENSIONS]
        if unknown_dims:
            raise ValueError(
                f"Unknown calibration dimension(s): {unknown_dims}. "
                f"Available: {list(ALL_CALIBRATION_DIMENSIONS)}"
            )

    selected = list(suite.scenarios)
    if scenario_ids:
        wanted_ids = set(scenario_ids)
        selected = [scenario for scenario in selected if scenario.id in wanted_ids]
    if dimensions:
        wanted_dims = set(dimensions)
        selected = [scenario for scenario in selected if scenario.dimension in wanted_dims]

    if not selected:
        raise ValueError("No scenarios matched the requested --scenario / --dimension filters")
    return selected

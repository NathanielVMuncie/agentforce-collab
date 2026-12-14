"""Pydantic v2 schema models and loader for AFC cooperative calibration scenarios."""

from __future__ import annotations

import json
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


class DeterministicCheckSpec(BaseModel):
    """Specification for one deterministic programmatic rubric check on an Atlas reply."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    check_type: CheckType
    description: str = Field(min_length=1)
    required: bool = True
    params: dict[str, Any] = Field(default_factory=dict)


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

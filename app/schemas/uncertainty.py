"""Schemas for uncertainty records and clarification questions."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, FiniteFloat, field_validator

from app.schemas.base import Schema

UncertaintyType = Literal[
    "missing_information",
    "ambiguous_requirement",
    "contradictory_requirement",
    "unsupported_assumption",
    "clarification_required",
]

UncertaintyImpact = Literal["critical", "high", "medium", "low"]

_TYPE_ALIASES: dict[str, UncertaintyType] = {
    "missing": "missing_information",
    "missing_info": "missing_information",
    "missing_data": "missing_information",
    "ambiguous": "ambiguous_requirement",
    "ambiguity": "ambiguous_requirement",
    "contradiction": "contradictory_requirement",
    "contradictory": "contradictory_requirement",
    "conflict": "contradictory_requirement",
    "unsupported": "unsupported_assumption",
    "assumption": "unsupported_assumption",
    "clarification": "clarification_required",
    "needs_clarification": "clarification_required",
}

_IMPACT_ALIASES: dict[str, UncertaintyImpact] = {
    "moderate": "medium",
    "major": "high",
    "severe": "critical",
    "minor": "low",
}


class UncertaintyDraft(Schema):
    """One uncertainty before a deterministic identifier is assigned."""

    description: str = Field(min_length=1, max_length=2000)
    type: UncertaintyType
    impact: UncertaintyImpact
    confidence: FiniteFloat = Field(ge=0, le=1)
    clarification_question: str = Field(min_length=1, max_length=1000)
    source_references: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("type", mode="before")
    @classmethod
    def normalize_type(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip().lower().replace(" ", "_").replace("-", "_")
            return _TYPE_ALIASES.get(normalized, normalized)
        return value

    @field_validator("impact", mode="before")
    @classmethod
    def normalize_impact(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip().lower()
            return _IMPACT_ALIASES.get(normalized, normalized)
        return value


class Uncertainty(UncertaintyDraft):
    """A persisted or reportable uncertainty with a stable identifier."""

    id: str = Field(min_length=1, max_length=64)


class UncertaintyExtraction(Schema):
    """Structured output returned by the optional LLM semantic pass."""

    uncertainties: list[UncertaintyDraft] = Field(default_factory=list, max_length=100)


class UncertaintyReport(Schema):
    """Clarification questions and uncertainty records to surface before analysis."""

    clarification_questions: list[str] = Field(default_factory=list, max_length=200)
    uncertainties: list[Uncertainty] = Field(default_factory=list, max_length=200)

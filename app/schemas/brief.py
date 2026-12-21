"""Schemas for normalized briefs, assumptions, and source references."""

from __future__ import annotations

from pydantic import Field, field_validator

from app.schemas.base import Schema

UNKNOWN = "unknown"


def _coerce_unknown(value: object) -> object:
    """Normalize empty or omitted values to the canonical unknown marker."""
    if value is None:
        return UNKNOWN
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped or stripped.lower() == UNKNOWN:
            return UNKNOWN
        return stripped
    return value


class RoomRequirement(Schema):
    """A room the brief asks for, with its stated purpose or ``unknown``."""

    name: str = Field(min_length=1, max_length=128)
    purpose: str = Field(default=UNKNOWN, min_length=1, max_length=500)
    quantity: int = Field(default=1, ge=1, le=100)
    source_references: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("purpose", mode="before")
    @classmethod
    def normalize_purpose(cls, value: object) -> object:
        return _coerce_unknown(value)


class FurnitureRequirement(Schema):
    """A furniture item requested by the brief and its placement context."""

    item: str = Field(min_length=1, max_length=128)
    room: str = Field(default=UNKNOWN, min_length=1, max_length=128)
    quantity: int = Field(default=1, ge=1, le=100)
    requirements: list[str] = Field(default_factory=list, max_length=20)
    source_references: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("room", mode="before")
    @classmethod
    def normalize_room(cls, value: object) -> object:
        return _coerce_unknown(value)


class BriefExtraction(Schema):
    """Structured requirements extracted from an unstructured client brief."""

    required_rooms: list[RoomRequirement] = Field(default_factory=list, max_length=100)
    client_preferences: list[str] = Field(default_factory=list, max_length=100)
    functional_requirements: list[str] = Field(default_factory=list, max_length=100)
    apartment_constraints: list[str] = Field(default_factory=list, max_length=100)
    furniture_requirements: list[FurnitureRequirement] = Field(
        default_factory=list,
        max_length=200,
    )
    success_criteria: list[str] = Field(default_factory=list, max_length=100)
    assumptions: list[str] = Field(default_factory=list, max_length=100)
    unknowns: list[str] = Field(default_factory=list, max_length=100)
    source_references: list[str] = Field(default_factory=list, max_length=100)


class StructuredBrief(BriefExtraction):
    """A normalized client brief that preserves the original client text."""

    original_brief: str = Field(min_length=1, max_length=20_000)

"""Schemas for normalized briefs, assumptions, and source references."""

from pydantic import Field

from app.schemas.base import Schema


class StructuredBrief(Schema):
    """A normalized client brief; extraction is populated by a future agent."""

    goals: list[str] = Field(default_factory=list, max_length=100)
    constraints: list[str] = Field(default_factory=list, max_length=100)
    preferences: list[str] = Field(default_factory=list, max_length=100)
    assumptions: list[str] = Field(default_factory=list, max_length=100)
    source_references: list[str] = Field(default_factory=list, max_length=100)

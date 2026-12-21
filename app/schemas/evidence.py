"""Evidence records emitted by deterministic geometry analysis."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, FiniteFloat

from app.schemas.base import Schema

EvidenceCategory = Literal[
    "geometry",
    "circulation",
    "daylight",
    "privacy",
    "furniture_clearances",
    "adjacency",
]


class EvidenceProvenance(Schema):
    """Deterministic provenance attached to every evidence record."""

    schema_version: str = Field(min_length=1, max_length=32)
    plan_hash: str = Field(min_length=8, max_length=128)
    engine: str = Field(min_length=1, max_length=128)


class Evidence(Schema):
    """An immutable, ID-addressable deterministic measurement or check."""

    id: str = Field(min_length=1, max_length=128)
    category: EvidenceCategory
    subject_ids: list[str] = Field(min_length=1, max_length=100)
    metric: str = Field(min_length=1, max_length=128)
    value: FiniteFloat | bool | str
    unit: str = Field(min_length=1, max_length=32)
    method: str = Field(min_length=1, max_length=512)
    provenance: EvidenceProvenance
    limitations: list[str] = Field(default_factory=list, max_length=50)

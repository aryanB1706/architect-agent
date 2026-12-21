"""Schemas for cross-specialist synthesis and disagreement records."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from app.schemas.base import Schema


class DisagreementDraft(Schema):
    """A proposed cross-agent conflict before a deterministic ID is assigned."""

    description: str = Field(min_length=1, max_length=2000)
    finding_ids: list[str] = Field(min_length=2, max_length=20)
    evidence_ids: list[str] = Field(min_length=1, max_length=100)
    tradeoff: str = Field(min_length=1, max_length=2000)
    alternatives: list[str] = Field(min_length=2, max_length=20)
    resolution_status: Literal["unresolved", "tradeoff_identified"]
    resolution_summary: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def references_must_be_unique(self) -> DisagreementDraft:
        if len(self.finding_ids) != len(set(self.finding_ids)):
            raise ValueError("finding_ids must be unique")
        if len(self.evidence_ids) != len(set(self.evidence_ids)):
            raise ValueError("evidence_ids must be unique")
        return self


class AgentDisagreement(DisagreementDraft):
    """A tradeoff or disagreement explicitly grounded in multiple findings."""

    id: str = Field(min_length=1, max_length=128)


class SynthesisDraft(Schema):
    """LLM-produced synthesis before its references are checked."""

    summary: str = Field(min_length=1, max_length=4000)
    key_finding_ids: list[str] = Field(default_factory=list, max_length=100)
    disagreements: list[DisagreementDraft] = Field(default_factory=list, max_length=50)


class ReviewSynthesis(Schema):
    """Validated cross-agent summary with exactly the retained disagreement records."""

    summary: str = Field(min_length=1, max_length=4000)
    key_finding_ids: list[str] = Field(default_factory=list, max_length=100)
    disagreements: list[AgentDisagreement] = Field(default_factory=list, max_length=50)

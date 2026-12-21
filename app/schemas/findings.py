"""Finding, recommendation, and human decision schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, FiniteFloat, model_validator

from app.schemas.base import Schema

Severity = Literal["critical", "high", "medium", "low"]
FindingType = Literal["verified", "potential_risk"]
FindingCategory = Literal[
    "circulation",
    "daylight",
    "privacy",
    "furniture_clearances",
    "adjacency",
]


class Recommendation(Schema):
    """An actionable recommendation grounded in evidence."""

    title: str = Field(min_length=1, max_length=256)
    description: str = Field(min_length=1, max_length=4000)
    evidence_ids: list[str] = Field(min_length=1, max_length=100)


class AgentFinding(Schema):
    """A specialist claim with evidence grounding and approval policy."""

    id: str = Field(min_length=1, max_length=128)
    agent: str = Field(min_length=1, max_length=64)
    category: FindingCategory
    severity: Severity
    title: str = Field(min_length=1, max_length=256)
    claim: str = Field(min_length=1, max_length=4000)
    evidence_ids: list[str] = Field(min_length=1, max_length=100)
    recommendation: Recommendation
    confidence: FiniteFloat = Field(ge=0, le=1)
    requires_human_approval: bool
    assumptions: list[str] = Field(default_factory=list, max_length=100)
    finding_type: FindingType = "potential_risk"
    grounding_status: Literal["supported", "unsupported"]

    @model_validator(mode="after")
    def high_severity_requires_approval(self) -> AgentFinding:
        if self.severity in {"critical", "high"} and not self.requires_human_approval:
            raise ValueError("critical and high findings require human approval")
        return self

    @model_validator(mode="after")
    def unsupported_findings_are_not_verified(self) -> AgentFinding:
        if self.finding_type == "verified" and self.grounding_status == "unsupported":
            raise ValueError("unsupported findings cannot be marked as verified")
        return self


class ApprovalDecisionInput(Schema):
    """A user's decision for one finding."""

    finding_id: UUID
    decision: Literal["accepted", "rejected"]


class ApprovalDecision(Schema):
    """A persisted decision associated with a finding."""

    finding_id: UUID
    decision: Literal["pending", "accepted", "rejected"]
    decided_at: datetime | None = None


class DecisionBatch(Schema):
    """One or more decisions submitted for a review."""

    decisions: list[ApprovalDecisionInput] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def finding_ids_must_be_unique(self) -> DecisionBatch:
        ids = [item.finding_id for item in self.decisions]
        if len(ids) != len(set(ids)):
            raise ValueError("a finding may appear only once in a decision batch")
        return self

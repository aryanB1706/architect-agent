"""Schemas for cross-specialist synthesis, duplicates, conflicts, and recommendations."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, FiniteFloat, model_validator

from app.schemas.base import Schema
from app.schemas.findings import AgentFinding, Severity

RecommendationVerificationStatus = Literal[
    "verified",
    "potential_risk",
    "needs_clarification",
]


class DuplicateGroupDraft(Schema):
    """A proposed group of duplicate findings before a deterministic ID is assigned."""

    canonical_finding_id: str = Field(min_length=1, max_length=128)
    finding_ids: list[str] = Field(min_length=2, max_length=50)
    shared_evidence_ids: list[str] = Field(default_factory=list, max_length=100)
    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def references_must_be_unique(self) -> DuplicateGroupDraft:
        if len(self.finding_ids) != len(set(self.finding_ids)):
            raise ValueError("finding_ids must be unique")
        if len(self.shared_evidence_ids) != len(set(self.shared_evidence_ids)):
            raise ValueError("shared_evidence_ids must be unique")
        if self.canonical_finding_id not in self.finding_ids:
            raise ValueError("canonical_finding_id must be included in finding_ids")
        return self


class DuplicateFindingGroup(DuplicateGroupDraft):
    """Validated group of duplicate specialist findings preserving every member ID."""

    id: str = Field(min_length=1, max_length=128)


class DisagreementDraft(Schema):
    """A proposed cross-agent conflict before a deterministic ID is assigned."""

    description: str = Field(min_length=1, max_length=2000)
    finding_ids: list[str] = Field(min_length=2, max_length=20)
    evidence_ids: list[str] = Field(min_length=1, max_length=100)
    evidence_explanation: str = Field(default="", max_length=2000)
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
    escalated: bool = False
    escalation_reason: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def unresolved_conflicts_must_escalate(self) -> AgentDisagreement:
        if self.resolution_status == "unresolved":
            self.escalated = True
            if not self.escalation_reason:
                self.escalation_reason = (
                    "Unresolved cross-agent conflict escalated for human review."
                )
        return self


class RecommendationDraft(Schema):
    """LLM-proposed recommendation before deterministic policy checks and ID assignment."""

    title: str = Field(min_length=1, max_length=256)
    problem: str = Field(min_length=1, max_length=2000)
    design_consequence: str = Field(min_length=1, max_length=2000)
    supporting_evidence: list[str] = Field(min_length=1, max_length=100)
    severity: Severity
    confidence: FiniteFloat = Field(ge=0, le=1)
    suggested_next_action: str = Field(min_length=1, max_length=2000)
    requires_human_approval: bool
    finding_ids: list[str] = Field(min_length=1, max_length=50)
    verification_status: RecommendationVerificationStatus = "potential_risk"

    @model_validator(mode="after")
    def references_must_be_unique(self) -> RecommendationDraft:
        if len(self.supporting_evidence) != len(set(self.supporting_evidence)):
            raise ValueError("supporting_evidence must be unique")
        if len(self.finding_ids) != len(set(self.finding_ids)):
            raise ValueError("finding_ids must be unique")
        return self


class SynthesizedRecommendation(RecommendationDraft):
    """Validated synthesis recommendation with mandatory fields and approval policy."""

    id: str = Field(min_length=1, max_length=128)
    escalated_conflict: bool = False

    @model_validator(mode="after")
    def enforce_approval_policy(self) -> SynthesizedRecommendation:
        if (
            self.severity in {"critical", "high"} or self.escalated_conflict
        ) and not self.requires_human_approval:
            raise ValueError("critical, high, and escalated conflict recommendations need approval")
        return self


class ClarificationItemDraft(Schema):
    """LLM-proposed clarification note tied to a specific finding."""

    finding_id: str = Field(min_length=1, max_length=128)
    question: str = Field(min_length=1, max_length=2000)
    reasons: list[str] = Field(min_length=1, max_length=20)


class ClarificationItem(Schema):
    """A finding flagged as needing clarification before being treated as settled."""

    id: str = Field(min_length=1, max_length=128)
    finding_id: str = Field(min_length=1, max_length=128)
    reasons: list[str] = Field(min_length=1, max_length=20)
    question: str = Field(min_length=1, max_length=2000)
    severity: Severity
    confidence: FiniteFloat = Field(ge=0, le=1)
    evidence_ids: list[str] = Field(default_factory=list, max_length=100)


class SynthesisDraft(Schema):
    """LLM-produced synthesis before its references and policies are enforced."""

    summary: str = Field(min_length=1, max_length=4000)
    key_finding_ids: list[str] = Field(default_factory=list, max_length=100)
    duplicate_groups: list[DuplicateGroupDraft] = Field(default_factory=list, max_length=50)
    disagreements: list[DisagreementDraft] = Field(default_factory=list, max_length=50)
    recommendations: list[RecommendationDraft] = Field(default_factory=list, max_length=100)
    clarifications: list[ClarificationItemDraft] = Field(default_factory=list, max_length=100)


class ReviewSynthesis(Schema):
    """Validated cross-agent synthesis combining findings, duplicates, conflicts, and actions."""

    summary: str = Field(min_length=1, max_length=4000)
    key_finding_ids: list[str] = Field(default_factory=list, max_length=100)
    combined_findings: list[AgentFinding] = Field(default_factory=list, max_length=500)
    prioritized_finding_ids: list[str] = Field(default_factory=list, max_length=500)
    verified_finding_ids: list[str] = Field(default_factory=list, max_length=500)
    low_confidence_finding_ids: list[str] = Field(default_factory=list, max_length=500)
    duplicate_groups: list[DuplicateFindingGroup] = Field(default_factory=list, max_length=50)
    disagreements: list[AgentDisagreement] = Field(default_factory=list, max_length=50)
    escalated_conflict_ids: list[str] = Field(default_factory=list, max_length=50)
    recommendations: list[SynthesizedRecommendation] = Field(default_factory=list, max_length=100)
    findings_requiring_clarification: list[ClarificationItem] = Field(
        default_factory=list,
        max_length=200,
    )

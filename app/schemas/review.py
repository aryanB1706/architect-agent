"""Review state and API response/error schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.schemas.base import Schema
from app.schemas.brief import StructuredBrief
from app.schemas.findings import AgentFinding, ApprovalDecision, Recommendation, Severity
from app.schemas.plan import ClientBrief
from app.schemas.synthesis import AgentDisagreement, ReviewSynthesis
from app.schemas.trace import ExecutionTraceEvent
from app.schemas.uncertainty import Uncertainty

ReviewStatus = Literal[
    "queued",
    "running",
    "awaiting_approval",
    "completed",
    "failed",
    "cancelled",
    "expired",
]

ApprovalStatus = Literal[
    "not_required",
    "pending",
    "approved",
    "rejected",
    "partially_approved",
]


class ApprovalItem(Schema):
    """A recommendation entry paired with its persisted human approval state."""

    finding_id: UUID
    agent: str
    category: str
    severity: Severity
    confidence: float
    decision: Literal["pending", "accepted", "rejected"]
    decided_at: datetime | None = None
    recommendation: Recommendation


class ReviewResponse(Schema):
    """Public status and available results for a review run."""

    run_id: UUID
    status: ReviewStatus
    approval_status: ApprovalStatus = "not_required"
    created_at: datetime
    updated_at: datetime
    client_brief: ClientBrief
    structured_brief: StructuredBrief | None = None
    uncertainties: list[Uncertainty] = Field(default_factory=list)
    clarification_questions: list[str] = Field(default_factory=list)
    findings: list[AgentFinding] = Field(default_factory=list)
    agent_disagreements: list[AgentDisagreement] = Field(default_factory=list)
    synthesis: ReviewSynthesis | None = None
    recommendations: list[Recommendation] = Field(default_factory=list)
    approvals: list[ApprovalItem] = Field(default_factory=list)
    decisions: list[ApprovalDecision] = Field(default_factory=list)
    errors: list[dict[str, object]] = Field(default_factory=list)
    traces: list[ExecutionTraceEvent] = Field(default_factory=list)


class ErrorBody(Schema):
    """Stable error payload returned by the API."""

    code: str
    message: str
    details: list[dict[str, object]] | dict[str, object] | None = None
    run_id: UUID | None = None


class ErrorResponse(Schema):
    """Consistent API error envelope."""

    error: ErrorBody


class ApprovalQueueDecision(Schema):
    """One human decision returned when resuming an approval interrupt."""

    finding_id: str = Field(min_length=1, max_length=128)
    decision: Literal["accepted", "rejected"]


class ApprovalQueueResume(Schema):
    """Complete decision set required to resume a paused review graph."""

    decisions: list[ApprovalQueueDecision] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_unique_findings(self) -> ApprovalQueueResume:
        """Reject duplicate decisions for a finding."""
        finding_ids = [item.finding_id for item in self.decisions]
        if len(finding_ids) != len(set(finding_ids)):
            raise ValueError("a finding may appear only once in an approval response")
        return self

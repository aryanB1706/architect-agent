"""Review state and API response/error schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.schemas.base import Schema
from app.schemas.brief import StructuredBrief
from app.schemas.findings import AgentFinding, ApprovalDecision, Recommendation
from app.schemas.plan import ClientBrief

ReviewStatus = Literal[
    "queued",
    "running",
    "awaiting_approval",
    "completed",
    "failed",
    "cancelled",
    "expired",
]


class ReviewResponse(Schema):
    """Public status and available results for a review run."""

    run_id: UUID
    status: ReviewStatus
    created_at: datetime
    updated_at: datetime
    client_brief: ClientBrief
    structured_brief: StructuredBrief | None = None
    findings: list[AgentFinding] = Field(default_factory=list)
    recommendations: list[Recommendation] = Field(default_factory=list)
    decisions: list[ApprovalDecision] = Field(default_factory=list)


class ErrorBody(Schema):
    """Stable error payload returned by the API."""

    code: str
    message: str
    details: list[dict[str, object]] | dict[str, object] | None = None
    run_id: UUID | None = None


class ErrorResponse(Schema):
    """Consistent API error envelope."""

    error: ErrorBody

"""Create and retrieve persisted review runs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApplicationError
from app.db.models import AgentFinding, Review
from app.db.repositories import get_review_with_details
from app.schemas.brief import StructuredBrief
from app.schemas.findings import AgentFinding as AgentFindingSchema
from app.schemas.findings import ApprovalDecision, Recommendation
from app.schemas.plan import ApartmentPlan, ClientBrief
from app.schemas.review import ApprovalItem, ApprovalStatus, ReviewResponse
from app.schemas.synthesis import AgentDisagreement, ReviewSynthesis
from app.schemas.trace import ExecutionTraceEvent
from app.schemas.uncertainty import Uncertainty


async def create_review(session: AsyncSession, plan: ApartmentPlan) -> ReviewResponse:
    """Persist a validated plan and return its newly generated run identifier."""
    review = Review(
        run_id=uuid4(),
        status="queued",
        original_brief=plan.brief.text,
        plan_data=plan.model_dump(mode="json"),
        # Initialize collections so response serialization never lazy-loads in async code.
        findings=[],
        traces=[],
    )
    session.add(review)
    await session.flush()
    return to_review_response(review)


async def get_review(session: AsyncSession, run_id: UUID) -> ReviewResponse:
    """Load a review, its persisted workflow outputs, recommendations, and approval state."""
    review = await get_review_with_details(session, run_id)
    if review is None:
        raise ApplicationError(
            "review_not_found",
            "No review exists for the supplied run_id",
            404,
            run_id=run_id,
        )
    return to_review_response(review)


def derive_approval_status(decisions: Sequence[ApprovalDecision]) -> ApprovalStatus:
    """Compute the aggregate human approval status from persisted decisions."""
    if not decisions:
        return "not_required"
    states = {item.decision for item in decisions}
    if "pending" in states:
        return "pending"
    if states == {"accepted"}:
        return "approved"
    if states == {"rejected"}:
        return "rejected"
    return "partially_approved"


def build_recommendation(finding: AgentFinding) -> Recommendation:
    """Build the API Recommendation schema while preserving the original stored text."""
    evidence_ids = [
        str(item["id"]) for item in finding.evidence if isinstance(item, dict) and item.get("id")
    ]
    if not evidence_ids:
        evidence_ids = [f"finding:{finding.id}"]
    return Recommendation(
        title=f"{finding.category.replace('_', ' ').title()} recommendation",
        description=finding.recommendation,
        evidence_ids=list(dict.fromkeys(evidence_ids)),
    )


def to_review_response(review: Review) -> ReviewResponse:
    """Convert persisted run state into its stable API response schema."""
    plan = ApartmentPlan.model_validate(review.plan_data)
    ordered_findings = sorted(review.findings, key=lambda item: (item.created_at, str(item.id)))
    recommendations: list[Recommendation] = []
    approvals: list[ApprovalItem] = []
    decisions: list[ApprovalDecision] = []

    for finding in ordered_findings:
        recommendation = build_recommendation(finding)
        recommendations.append(recommendation)
        if finding.approval_decision is not None:
            decision = ApprovalDecision(
                finding_id=finding.id,
                decision=finding.approval_decision.decision,
                decided_at=finding.approval_decision.decided_at,
            )
            decisions.append(decision)
            approvals.append(
                ApprovalItem(
                    finding_id=finding.id,
                    agent=finding.agent_name,
                    category=finding.category,
                    severity=finding.severity,
                    confidence=finding.confidence,
                    decision=finding.approval_decision.decision,
                    decided_at=finding.approval_decision.decided_at,
                    recommendation=recommendation,
                )
            )

    structured_brief = _parse_optional(StructuredBrief, review.structured_brief)
    report: Mapping[str, Any] = review.final_report or {}

    uncertainties = _parse_list(Uncertainty, report.get("uncertainties"))
    clarification_questions = [
        str(item) for item in report.get("clarification_questions", []) if isinstance(item, str)
    ]
    findings = _parse_list(AgentFindingSchema, report.get("specialist_findings"))
    agent_disagreements = _parse_list(AgentDisagreement, report.get("agent_disagreements"))
    synthesis = _parse_optional(ReviewSynthesis, report.get("synthesis"))
    raw_errors = report.get("errors")
    errors: list[dict[str, object]] = (
        [dict(item) for item in raw_errors if isinstance(item, Mapping)]
        if isinstance(raw_errors, list)
        else []
    )
    traces = [
        ExecutionTraceEvent(
            id=trace.id,
            agent_name=trace.agent_name,
            step_name=trace.step_name,
            tool_name=trace.tool_name,
            status=trace.status,
            latency_ms=trace.latency_ms,
            error_message=trace.error_message,
            created_at=trace.created_at,
        )
        for trace in sorted(review.traces, key=lambda item: (item.created_at, str(item.id)))
    ]

    return ReviewResponse(
        run_id=review.run_id,
        status=review.status,
        approval_status=derive_approval_status(decisions),
        created_at=review.created_at,
        updated_at=review.updated_at,
        client_brief=ClientBrief.model_validate(plan.brief),
        structured_brief=structured_brief,
        uncertainties=uncertainties,
        clarification_questions=clarification_questions,
        findings=findings,
        agent_disagreements=agent_disagreements,
        synthesis=synthesis,
        recommendations=recommendations,
        approvals=approvals,
        decisions=decisions,
        errors=errors,
        traces=traces,
    )


def _parse_optional(model: type[Any], payload: Any) -> Any | None:
    """Validate an optional JSONB object without crashing retrieval on legacy rows."""
    if not payload or not isinstance(payload, Mapping):
        return None
    try:
        return model.model_validate(payload)
    except ValidationError:
        return None


def _parse_list(model: type[Any], payload: Any) -> list[Any]:
    """Validate a JSONB list of Pydantic models while ignoring malformed entries."""
    if not isinstance(payload, list):
        return []
    parsed: list[Any] = []
    for item in payload:
        if not isinstance(item, Mapping):
            continue
        try:
            parsed.append(model.model_validate(item))
        except ValidationError:
            continue
    return parsed

"""Create and retrieve persisted review runs."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import ApplicationError
from app.db.models import AgentFinding, Review
from app.schemas.findings import ApprovalDecision, Recommendation
from app.schemas.plan import ApartmentPlan, ClientBrief
from app.schemas.review import ApprovalItem, ApprovalStatus, ReviewResponse


async def create_review(session: AsyncSession, plan: ApartmentPlan) -> ReviewResponse:
    """Persist a validated plan and return its newly generated run identifier."""
    review = Review(
        run_id=uuid4(),
        status="queued",
        original_brief=plan.brief.text,
        plan_data=plan.model_dump(mode="json"),
    )
    session.add(review)
    await session.flush()
    return to_review_response(review)


async def get_review(session: AsyncSession, run_id: UUID) -> ReviewResponse:
    """Load a review, its preserved recommendations, and its approval state."""
    statement = (
        select(Review)
        .options(selectinload(Review.findings).selectinload(AgentFinding.approval_decision))
        .where(Review.run_id == run_id)
    )
    review = await session.scalar(statement)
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

    return ReviewResponse(
        run_id=review.run_id,
        status=review.status,
        approval_status=derive_approval_status(decisions),
        created_at=review.created_at,
        updated_at=review.updated_at,
        client_brief=ClientBrief.model_validate(plan.brief),
        recommendations=recommendations,
        approvals=approvals,
        decisions=decisions,
    )

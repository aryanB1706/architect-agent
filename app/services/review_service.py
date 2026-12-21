"""Create and retrieve persisted review runs."""

from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import ApplicationError
from app.db.models import AgentFinding, Review
from app.schemas.findings import ApprovalDecision
from app.schemas.plan import ApartmentPlan, ClientBrief
from app.schemas.review import ReviewResponse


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
    """Load a review and its approval decisions by run identifier."""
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


def to_review_response(review: Review) -> ReviewResponse:
    """Convert persisted run state into its stable API response schema."""
    plan = ApartmentPlan.model_validate(review.plan_data)
    decisions = [
        ApprovalDecision(
            finding_id=finding.id,
            decision=finding.approval_decision.decision,
            decided_at=finding.approval_decision.decided_at,
        )
        for finding in review.findings
        if finding.approval_decision is not None
    ]
    return ReviewResponse(
        run_id=review.run_id,
        status=review.status,
        created_at=review.created_at,
        updated_at=review.updated_at,
        client_brief=ClientBrief.model_validate(plan.brief),
        decisions=decisions,
    )

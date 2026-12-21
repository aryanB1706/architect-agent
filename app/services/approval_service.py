"""Validate and persist human decisions for awaiting review runs."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import ApplicationError
from app.db.models import AgentFinding, ApprovalDecision, Review, utcnow
from app.schemas.findings import DecisionBatch
from app.schemas.review import ReviewResponse
from app.services.review_service import to_review_response


async def submit_decisions(
    session: AsyncSession,
    run_id: UUID,
    batch: DecisionBatch,
) -> ReviewResponse:
    """Persist idempotent decisions for findings belonging to an awaiting run."""
    review = await session.scalar(
        select(Review)
        .with_for_update()
        .options(selectinload(Review.findings).selectinload(AgentFinding.approval_decision))
        .where(Review.run_id == run_id)
    )
    if review is None:
        raise ApplicationError(
            "review_not_found",
            "No review exists for the supplied run_id",
            404,
            run_id=run_id,
        )
    if review.status != "awaiting_approval":
        raise ApplicationError(
            "review_not_awaiting_approval",
            "Decisions can only be submitted while a review awaits approval",
            409,
            run_id=run_id,
        )

    findings = {finding.id: finding for finding in review.findings}
    for submitted in batch.decisions:
        finding = findings.get(submitted.finding_id)
        if finding is None:
            raise ApplicationError(
                "finding_not_found",
                "The finding does not belong to this review",
                404,
                run_id=run_id,
                details={"finding_id": str(submitted.finding_id)},
            )
        existing = finding.approval_decision
        if existing is not None:
            if existing.decision != submitted.decision:
                raise ApplicationError(
                    "decision_conflict",
                    "A different decision has already been recorded for this finding",
                    409,
                    run_id=run_id,
                    details={"finding_id": str(submitted.finding_id)},
                )
            continue
        decision = ApprovalDecision(
            finding_id=finding.id,
            decision=submitted.decision,
            decided_at=utcnow(),
        )
        session.add(decision)
        finding.approval_decision = decision

    await session.flush()
    return to_review_response(review)

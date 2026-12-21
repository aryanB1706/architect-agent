"""Queue major recommendations and persist human approval decisions."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import ApplicationError
from app.db.models import AgentFinding, ApprovalDecision, utcnow
from app.db.repositories import get_review_with_details
from app.schemas.findings import DecisionBatch
from app.schemas.review import ReviewResponse
from app.services.review_service import to_review_response


async def enqueue_major_approvals(
    session: AsyncSession,
    run_id: UUID,
    findings: Sequence[AgentFinding] | None = None,
) -> ReviewResponse:
    """Place major recommendations into the pending approval queue; never auto-accept."""
    review = await get_review_with_details(session, run_id, for_update=True)
    if review is None:
        raise ApplicationError(
            "review_not_found",
            "No review exists for the supplied run_id",
            404,
            run_id=run_id,
        )

    approval_severities = get_settings().approval_severities
    if findings is not None:
        known_ids = {item.id for item in review.findings}
        for finding in findings:
            if finding.id not in known_ids:
                finding.review_id = review.id
                # New objects have no loaded relationship; mark it explicitly so
                # serialization after the flush cannot trigger async lazy loading.
                state = sa_inspect(finding)
                if (state.pending or state.transient) and finding.approval_decision is None:
                    finding.approval_decision = None
                session.add(finding)
                review.findings.append(finding)
                known_ids.add(finding.id)

    has_pending = False
    for finding in review.findings:
        if finding.severity.lower() not in approval_severities:
            continue
        if finding.approval_decision is None:
            decision = ApprovalDecision(
                finding_id=finding.id,
                decision="pending",
                decided_at=None,
            )
            session.add(decision)
            finding.approval_decision = decision
            has_pending = True
        elif finding.approval_decision.decision == "pending":
            has_pending = True

    if has_pending:
        review.status = "awaiting_approval"
        review.updated_at = utcnow()

    await session.flush()
    return to_review_response(review)


async def submit_decisions(
    session: AsyncSession,
    run_id: UUID,
    batch: DecisionBatch,
) -> ReviewResponse:
    """Persist human accepted/rejected decisions and track final approval state."""
    review = await get_review_with_details(session, run_id, for_update=True)
    if review is None:
        raise ApplicationError(
            "review_not_found",
            "No review exists for the supplied run_id",
            404,
            run_id=run_id,
        )
    if review.status not in {"awaiting_approval", "completed"}:
        raise ApplicationError(
            "review_not_awaiting_approval",
            "Decisions can only be submitted while a review awaits approval",
            409,
            run_id=run_id,
        )

    findings = {finding.id: finding for finding in review.findings}
    if review.status == "completed":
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
            if existing is None:
                raise ApplicationError(
                    "review_not_awaiting_approval",
                    "Decisions can only be submitted while a review awaits approval",
                    409,
                    run_id=run_id,
                )
            if existing.decision != submitted.decision:
                raise ApplicationError(
                    "decision_conflict",
                    "A different decision has already been recorded for this finding",
                    409,
                    run_id=run_id,
                    details={"finding_id": str(submitted.finding_id)},
                )
        return to_review_response(review)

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
            if existing.decision == "pending":
                existing.decision = submitted.decision
                existing.decided_at = utcnow()
                continue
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

    approval_severities = get_settings().approval_severities
    pending_exists = any(
        finding.approval_decision is not None and finding.approval_decision.decision == "pending"
        for finding in review.findings
    )
    missing_major_decision = any(
        finding.severity.lower() in approval_severities and finding.approval_decision is None
        for finding in review.findings
    )
    has_any_decision = any(finding.approval_decision is not None for finding in review.findings)

    review.updated_at = utcnow()
    if has_any_decision and not pending_exists and not missing_major_decision:
        review.status = "completed"

    await session.flush()
    return to_review_response(review)

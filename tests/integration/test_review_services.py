"""PostgreSQL integration tests for review and decision services."""

import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.errors import ApplicationError
from app.db.models import AgentFinding, Review
from app.db.session import session_scope
from app.schemas.findings import ApprovalDecisionInput, DecisionBatch
from app.schemas.plan import ApartmentPlan
from app.services.approval_service import enqueue_major_approvals, submit_decisions
from app.services.review_service import create_review, get_review

pytestmark = pytest.mark.integration


async def test_review_lifecycle_persists_plan_and_idempotent_decision() -> None:
    plan_path = Path(__file__).parents[1] / "fixtures" / "sample_plan.json"
    plan = ApartmentPlan.model_validate(json.loads(plan_path.read_text(encoding="utf-8")))
    high_id = uuid.uuid4()
    low_id = uuid.uuid4()
    run_id: uuid.UUID | None = None

    try:
        async with session_scope() as session:
            created = await create_review(session, plan)
            run_id = created.run_id
            review = await session.scalar(select(Review).where(Review.run_id == run_id))
            assert review is not None
            await enqueue_major_approvals(
                session,
                run_id,
                findings=[
                    AgentFinding(
                        id=high_id,
                        review_id=review.id,
                        agent_name="daylight",
                        category="daylight",
                        severity="high",
                        confidence=0.8,
                        evidence=[{"id": "EV-1"}],
                        assumptions=[],
                        recommendation="Review the window opening.",
                    ),
                    AgentFinding(
                        id=low_id,
                        review_id=review.id,
                        agent_name="privacy",
                        category="privacy",
                        severity="low",
                        confidence=0.7,
                        evidence=[{"id": "EV-2"}],
                        assumptions=[],
                        recommendation="Monitor privacy preference.",
                    ),
                ],
            )

        async with session_scope() as session:
            loaded = await get_review(session, run_id)
            assert loaded.status == "awaiting_approval"
            assert loaded.approval_status == "pending"
            assert loaded.client_brief.text == plan.brief.text
            assert len(loaded.approvals) == 1
            assert loaded.approvals[0].finding_id == high_id
            assert loaded.approvals[0].decision == "pending"
            assert loaded.approvals[0].decided_at is None
            assert loaded.approvals[0].recommendation.description == "Review the window opening."

            batch = DecisionBatch(
                decisions=[ApprovalDecisionInput(finding_id=high_id, decision="accepted")]
            )
            decided = await submit_decisions(session, run_id, batch)
            repeated = await submit_decisions(session, run_id, batch)
            assert decided.status == "completed"
            assert decided.approval_status == "approved"
            assert decided.decisions == repeated.decisions
            assert decided.decisions[0].decision == "accepted"
            assert decided.decisions[0].decided_at is not None
            assert decided.approvals[0].recommendation.description == "Review the window opening."

            with pytest.raises(ApplicationError) as conflict:
                await submit_decisions(
                    session,
                    run_id,
                    DecisionBatch(
                        decisions=[ApprovalDecisionInput(finding_id=high_id, decision="rejected")]
                    ),
                )
            assert conflict.value.code == "decision_conflict"
    finally:
        if run_id is not None:
            async with session_scope() as session:
                review = await session.scalar(select(Review).where(Review.run_id == run_id))
                if review is not None:
                    await session.delete(review)


async def test_submit_decisions_rejects_nonexistent_review_in_postgres() -> None:
    async with session_scope() as session:
        with pytest.raises(ApplicationError) as exc_info:
            await submit_decisions(
                session,
                uuid.uuid4(),
                DecisionBatch(
                    decisions=[ApprovalDecisionInput(finding_id=uuid.uuid4(), decision="accepted")]
                ),
            )
        assert exc_info.value.code == "review_not_found"

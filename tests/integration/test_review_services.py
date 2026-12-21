"""PostgreSQL integration tests for review and decision services."""

import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db.models import AgentFinding, Review
from app.db.session import session_scope
from app.schemas.findings import ApprovalDecisionInput, DecisionBatch
from app.schemas.plan import ApartmentPlan
from app.services.approval_service import submit_decisions
from app.services.review_service import create_review, get_review

pytestmark = pytest.mark.integration


async def test_review_lifecycle_persists_plan_and_idempotent_decision() -> None:
    plan_path = Path(__file__).parents[1] / "fixtures" / "sample_plan.json"
    plan = ApartmentPlan.model_validate(json.loads(plan_path.read_text(encoding="utf-8")))
    finding_id = uuid.uuid4()
    run_id: uuid.UUID | None = None

    try:
        async with session_scope() as session:
            created = await create_review(session, plan)
            run_id = created.run_id
            review = await session.scalar(select(Review).where(Review.run_id == run_id))
            assert review is not None
            review.status = "awaiting_approval"
            session.add(
                AgentFinding(
                    id=finding_id,
                    review_id=review.id,
                    agent_name="daylight",
                    category="daylight",
                    severity="high",
                    confidence=0.8,
                    evidence=[{"id": "EV-1"}],
                    assumptions=[],
                    recommendation="Review the window opening.",
                )
            )

        async with session_scope() as session:
            loaded = await get_review(session, run_id)
            assert loaded.status == "awaiting_approval"
            assert loaded.client_brief.text == plan.brief.text

            batch = DecisionBatch(
                decisions=[ApprovalDecisionInput(finding_id=finding_id, decision="accepted")]
            )
            decided = await submit_decisions(session, run_id, batch)
            repeated = await submit_decisions(session, run_id, batch)
            assert decided.decisions == repeated.decisions
            assert decided.decisions[0].decision == "accepted"
    finally:
        if run_id is not None:
            async with session_scope() as session:
                review = await session.scalar(select(Review).where(Review.run_id == run_id))
                if review is not None:
                    await session.delete(review)

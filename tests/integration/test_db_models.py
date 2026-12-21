"""Integration tests for ORM models, relationships, and transaction handling."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.db.models import AgentFinding, AgentTrace, ApprovalDecision, Review
from app.db.session import session_scope

pytestmark = pytest.mark.integration


async def test_review_relationships_and_cascade() -> None:
    review_id = uuid.uuid4()
    run_id = uuid.uuid4()

    async with session_scope() as session:
        review = Review(
            id=review_id,
            run_id=run_id,
            status="running",
            original_brief="Bright living room and private primary bedroom.",
            plan_data={"schema_version": "1.0"},
            structured_brief={"goals": ["daylight"]},
            final_report={"summary": "ok"},
        )
        finding = AgentFinding(
            review=review,
            agent_name="daylight",
            category="daylight",
            severity="high",
            confidence=0.82,
            evidence=[{"id": "EV-001", "value": 0.11}],
            assumptions=["North is up"],
            recommendation="Enlarge the living room window.",
        )
        decision = ApprovalDecision(finding=finding, decision="pending")
        trace = AgentTrace(
            review=review,
            agent_name="daylight",
            step_name="review_room",
            tool_name="evidence.lookup",
            status="completed",
            latency_ms=42,
        )
        session.add_all([review, finding, decision, trace])
        await session.flush()
        assert review.created_at.tzinfo is not None
        assert finding.approval_decision is decision

    async with session_scope() as session:
        loaded = await session.scalar(
            select(Review)
            .options(
                selectinload(Review.findings).selectinload(AgentFinding.approval_decision),
                selectinload(Review.traces),
            )
            .where(Review.id == review_id)
        )
        assert loaded is not None
        assert loaded.run_id == run_id
        assert loaded.status == "running"
        assert loaded.plan_data == {"schema_version": "1.0"}
        assert loaded.structured_brief == {"goals": ["daylight"]}
        assert len(loaded.findings) == 1
        assert loaded.findings[0].evidence == [{"id": "EV-001", "value": 0.11}]
        assert loaded.findings[0].approval_decision is not None
        assert loaded.findings[0].approval_decision.decision == "pending"
        assert len(loaded.traces) == 1
        assert loaded.traces[0].latency_ms == 42

        await session.delete(loaded)

    async with session_scope() as session:
        assert await session.scalar(select(Review).where(Review.id == review_id)) is None
        assert (
            await session.scalar(select(AgentFinding).where(AgentFinding.review_id == review_id))
            is None
        )


async def test_session_scope_rolls_back_on_error() -> None:
    run_id = uuid.uuid4()

    with pytest.raises(RuntimeError, match="boom"):
        async with session_scope() as session:
            session.add(
                Review(
                    run_id=run_id,
                    status="queued",
                    original_brief="Should be rolled back",
                )
            )
            await session.flush()
            raise RuntimeError("boom")

    async with session_scope() as session:
        assert await session.scalar(select(Review).where(Review.run_id == run_id)) is None

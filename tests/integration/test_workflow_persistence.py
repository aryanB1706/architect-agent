"""PostgreSQL integration tests for full workflow persistence and retrieval."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import select

from app.db.models import Review
from app.db.session import session_scope
from app.geometry import tools as geometry_tools
from app.orchestration.geometry_tools import build_geometry_tools
from app.orchestration.graph import build_review_graph
from app.schemas.findings import ApprovalDecisionInput, DecisionBatch
from app.schemas.plan import ApartmentPlan
from app.services.approval_service import submit_decisions
from app.services.review_service import create_review, get_review
from app.services.runner import execute_review_run
from app.services.trace_service import get_review_traces
from tests.unit.test_review_graph import (
    FakeBriefAnalyst,
    FakeDependencies,
    FakeSpecialist,
    FakeSynthesizer,
    FakeUncertaintyDetector,
    make_finding,
)

pytestmark = pytest.mark.integration


async def test_full_workflow_persists_and_retrieves_all_stages_in_postgres() -> None:
    plan_path = Path(__file__).parents[1] / "fixtures" / "sample_plan.json"
    plan = ApartmentPlan.model_validate(json.loads(plan_path.read_text(encoding="utf-8")))
    run_id: UUID | None = None

    finding = make_finding("daylight", "daylight", severity="high")
    deps = FakeDependencies(
        brief_analyst=FakeBriefAnalyst(),
        uncertainty_detector=FakeUncertaintyDetector(),
        specialists={"daylight": FakeSpecialist("daylight", finding, delay=0.0)},
        synthesizer=FakeSynthesizer(),
        geometry_tools={
            tool.name: tool
            for tool in build_geometry_tools()
            if tool.name == geometry_tools.TOOL_VALIDATE_PLAN_GEOMETRY
        },
    )
    graph = build_review_graph(dependencies=deps)

    try:
        async with session_scope() as session:
            created = await create_review(session, plan)
            run_id = created.run_id

        async with session_scope() as session:
            executed = await execute_review_run(session, run_id, graph=graph)
            assert executed.status == "awaiting_approval"
            assert executed.approval_status == "pending"

        async with session_scope() as session:
            loaded = await get_review(session, run_id)
            assert loaded.run_id == run_id
            assert loaded.status == "awaiting_approval"
            assert loaded.structured_brief is not None
            assert loaded.synthesis is not None
            assert len(loaded.findings) == 1
            assert len(loaded.approvals) == 1
            assert loaded.approvals[0].decision == "pending"
            assert loaded.approvals[0].decided_at is None
            assert any(
                trace.tool_name == geometry_tools.TOOL_VALIDATE_PLAN_GEOMETRY
                for trace in loaded.traces
            )

            traces = await get_review_traces(session, run_id)
            assert len(traces.traces) == len(loaded.traces)

            decided = await submit_decisions(
                session,
                run_id,
                DecisionBatch(
                    decisions=[
                        ApprovalDecisionInput(
                            finding_id=loaded.approvals[0].finding_id,
                            decision="accepted",
                        )
                    ]
                ),
            )
            assert decided.status == "completed"
            assert decided.approval_status == "approved"
    finally:
        if run_id is not None:
            async with session_scope() as session:
                review = await session.scalar(select(Review).where(Review.run_id == run_id))
                if review is not None:
                    await session.delete(review)

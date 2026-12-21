"""End-to-end failure-path tests for every required error scenario.

Scenarios covered:
1. Missing plan file
2. Unreadable plan file
3. Invalid JSON geometry
4. Missing room dimensions
5. Contradictory client requirements
6. Groq API timeout
7. Invalid LLM structured output
8. PostgreSQL connection failure
9. Specialist agent failure
10. Invalid approval request

Plus persistence invariants: partial results survive an unexpected crash and an
incomplete run is never persisted as completed.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

from app.agents.llm import LLMGateway
from app.agents.uncertainty import UncertaintyDetectionAgent
from app.core.config import Settings, get_settings
from app.core.errors import LLMError, LLMValidationError
from app.db.session import get_db
from app.main import app
from app.orchestration.graph import build_review_graph, run_review
from app.orchestration.state import create_initial_review_state
from app.schemas.brief import BriefExtraction
from app.schemas.plan import AdjacencyRequirement, ApartmentConstraints
from app.services.runner import execute_review_run, persist_review_state
from tests.unit.test_brief_extractor import (
    FakeChatModel,
    make_invalid_response,
    make_structured_response,
)
from tests.unit.test_persistence_observability import FakeAsyncSession, make_review
from tests.unit.test_review_graph import (
    make_dependencies,
    make_finding,
    read_plan,
)
from tests.unit.test_uncertainty_agent import base_raw_plan, make_structured_brief


def _headers() -> dict[str, str]:
    return {"X-API-Key": get_settings().api_key}


# ---------------------------------------------------------------------------
# 1-4: Plan submission failures
# ---------------------------------------------------------------------------


def test_missing_plan_file_returns_actionable_error() -> None:
    response = TestClient(app).post(
        "/v1/reviews",
        files={"other": ("plan.json", b"{}", "application/json")},
        headers=_headers(),
    )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "plan_file_required"
    assert "file" in error["message"]


def test_unreadable_plan_file_returns_actionable_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing_read(self: UploadFile, size: int = -1) -> bytes:
        raise OSError("simulated disk failure")

    monkeypatch.setattr(UploadFile, "read", failing_read)

    response = TestClient(app).post(
        "/v1/reviews",
        files={"file": ("plan.json", b"{}", "application/json")},
        headers=_headers(),
    )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "plan_unreadable"
    assert "simulated disk failure" not in str(error)


def test_undecodable_plan_file_returns_invalid_plan() -> None:
    response = TestClient(app).post(
        "/v1/reviews",
        content=b"\xff\xfe\x00",
        headers={**_headers(), "Content-Type": "application/json"},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_plan"


def test_invalid_json_geometry_returns_validation_details() -> None:
    client = TestClient(app)

    malformed = client.post(
        "/v1/reviews",
        content=b"{not valid json",
        headers={**_headers(), "Content-Type": "application/json"},
    )
    assert malformed.status_code == 422
    assert malformed.json()["error"]["code"] == "invalid_plan"
    assert malformed.json()["error"]["details"]

    plan = read_plan()
    plan["levels"][0]["rooms"][0]["polygon"] = [[0, 0], [1000, 1000]]
    invalid_geometry = client.post("/v1/reviews", json=plan, headers=_headers())

    assert invalid_geometry.status_code == 422
    error = invalid_geometry.json()["error"]
    assert error["code"] == "invalid_plan"
    assert any("polygon" in str(item.get("location")) for item in error["details"])


def test_missing_room_dimensions_are_rejected_with_field_details() -> None:
    plan = read_plan()
    plan["levels"][0]["rooms"][0].pop("polygon")

    response = TestClient(app).post("/v1/reviews", json=plan, headers=_headers())

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "invalid_plan"
    assert any(
        "polygon" in str(item.get("location")) and item.get("type") == "missing"
        for item in error["details"]
    )


# ---------------------------------------------------------------------------
# 5: Contradictory client requirements
# ---------------------------------------------------------------------------


async def test_contradictory_client_requirements_are_surfaced_as_uncertainties() -> None:
    constraints = ApartmentConstraints(
        adjacency_requirements=[
            AdjacencyRequirement(
                id="A1",
                room_a="room-kitchen",
                room_b="room-living",
                relation="required",
            ),
            AdjacencyRequirement(
                id="A2",
                room_a="room-kitchen",
                room_b="room-living",
                relation="prohibited_direct_access",
            ),
        ]
    )
    agent = UncertaintyDetectionAgent(enable_semantic_analysis=False)

    report = await agent.detect(
        "Kitchen must connect to the living room and must not connect to it.",
        make_structured_brief(),
        constraints,
        base_raw_plan(),
    )

    contradictions = [
        item for item in report.uncertainties if item.type == "contradictory_requirement"
    ]
    adjacency_conflict = next(
        item
        for item in contradictions
        if "adjacency requirements conflict" in item.description.lower()
    )
    assert "Kitchen" in adjacency_conflict.description
    assert "Living" in adjacency_conflict.description
    assert "direct access" in adjacency_conflict.clarification_question
    assert all(item.clarification_question for item in contradictions)


# ---------------------------------------------------------------------------
# 6-7: LLM transport and structured-output failures
# ---------------------------------------------------------------------------


class TimeoutRunnable:
    """Fake structured-output runnable that sleeps before answering."""

    def __init__(self, delays: list[float], responses: list[Any]) -> None:
        self.delays = delays
        self.responses = responses
        self.calls = 0

    async def ainvoke(self, messages: list[Any]) -> Any:
        self.calls += 1
        await asyncio.sleep(self.delays.pop(0))
        return self.responses.pop(0)


class TimeoutChatModel:
    """Fake chat model returning the timeout runnable for any schema."""

    def __init__(self, runnable: TimeoutRunnable) -> None:
        self.runnable = runnable

    def with_structured_output(
        self,
        schema: Any,
        *,
        include_raw: bool = False,
        **kwargs: Any,
    ) -> TimeoutRunnable:
        return self.runnable


async def test_groq_timeout_is_retried_then_reported() -> None:
    runnable = TimeoutRunnable([5.0, 5.0], [])
    gateway = LLMGateway(
        settings=Settings(llm_timeout_seconds=1, llm_max_retries=2),
        chat_model=TimeoutChatModel(runnable),  # type: ignore[arg-type]
    )

    with pytest.raises(LLMError) as exc_info:
        await gateway.structured(
            output_schema=BriefExtraction,
            messages=[HumanMessage(content="brief")],
        )

    assert exc_info.value.code == "llm_unavailable"
    assert runnable.calls == 2


async def test_groq_timeout_then_success_returns_valid_output() -> None:
    runnable = TimeoutRunnable(
        [5.0, 0.0],
        [make_structured_response({"required_rooms": []})],
    )
    gateway = LLMGateway(
        settings=Settings(llm_timeout_seconds=1, llm_max_retries=2),
        chat_model=TimeoutChatModel(runnable),  # type: ignore[arg-type]
    )

    result = await gateway.structured(
        output_schema=BriefExtraction,
        messages=[HumanMessage(content="brief")],
    )

    assert result.attempts == 2
    assert result.output.required_rooms == []


async def test_invalid_llm_structured_output_fails_after_one_repair() -> None:
    model = FakeChatModel(
        [
            make_invalid_response("first failure"),
            make_invalid_response("second failure"),
        ]
    )
    gateway = LLMGateway(
        settings=Settings(llm_max_retries=1),
        chat_model=model,  # type: ignore[arg-type]
    )

    with pytest.raises(LLMValidationError) as exc_info:
        await gateway.structured(
            output_schema=BriefExtraction,
            messages=[HumanMessage(content="brief")],
        )

    assert exc_info.value.code == "llm_output_invalid"
    assert len(model.runnable.calls) == 2


# ---------------------------------------------------------------------------
# 8: PostgreSQL connection failure
# ---------------------------------------------------------------------------


def test_database_connection_failure_returns_503_envelope() -> None:
    async def failing_db() -> AsyncIterator[AsyncSession]:
        raise OperationalError("SELECT 1", {}, OSError("connection refused"))
        yield  # pragma: no cover

    app.dependency_overrides[get_db] = failing_db
    try:
        response = TestClient(app).get(
            f"/v1/reviews/{uuid4()}",
            headers=_headers(),
        )
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "database_unavailable"
    assert "connection refused" not in str(error)


# ---------------------------------------------------------------------------
# 9: Specialist agent failure
# ---------------------------------------------------------------------------


async def test_specialist_failure_preserves_completed_findings() -> None:
    dependencies = make_dependencies(
        findings={"circulation": make_finding("circulation", "circulation")},
        failed_agents={"daylight"},
    )
    graph = build_review_graph(dependencies=dependencies, checkpointer=InMemorySaver())

    result = await run_review(graph, create_initial_review_state(uuid4(), read_plan()))

    assert result["status"] == "completed"
    assert [item["id"] for item in result["specialist_findings"]] == ["FND-circulation-001"]
    assert any(item.get("agent") == "daylight" for item in result["errors"])
    assert any(
        trace["node"] == "specialist_daylight" and trace["status"] == "failed"
        for trace in result["execution_traces"]
    )


# ---------------------------------------------------------------------------
# 10: Invalid approval request
# ---------------------------------------------------------------------------


def test_invalid_approval_request_is_rejected() -> None:
    client = TestClient(app)

    empty_batch = client.post(
        f"/v1/reviews/{uuid4()}/decisions",
        json={"decisions": []},
        headers=_headers(),
    )
    invalid_decision = client.post(
        f"/v1/reviews/{uuid4()}/decisions",
        json={"decisions": [{"finding_id": str(uuid4()), "decision": "maybe"}]},
        headers=_headers(),
    )

    assert empty_batch.status_code == 422
    assert empty_batch.json()["error"]["code"] == "validation_error"
    assert invalid_decision.status_code == 422
    assert invalid_decision.json()["error"]["code"] == "validation_error"


# ---------------------------------------------------------------------------
# Persistence invariants: partial results and never-completed safeguards
# ---------------------------------------------------------------------------


class _Snapshot:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values


class PartialCheckpointGraph:
    """Fake compiled graph exposing checkpointed state after a crash."""

    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values
        self.configs: list[dict[str, Any]] = []

    async def aget_state(self, config: dict[str, Any]) -> _Snapshot:
        self.configs.append(config)
        return _Snapshot(self.values)


async def test_execute_review_run_preserves_checkpointed_findings_on_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    review = make_review()
    session = FakeAsyncSession(review)
    finding = make_finding("circulation", "circulation")
    graph = PartialCheckpointGraph(
        {
            "specialist_findings": [finding.model_dump(mode="json")],
            "execution_traces": [
                {
                    "event_id": f"{review.run_id}:specialist_circulation:completed",
                    "node": "specialist_circulation",
                    "status": "completed",
                    "latency_ms": 5,
                }
            ],
        }
    )

    async def failing_run_review(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("checkpoint backend dropped the connection")

    monkeypatch.setattr("app.services.runner.run_review", failing_run_review)

    response = await execute_review_run(session, review.run_id, graph=graph)  # type: ignore[arg-type]

    assert response.status == "failed"
    assert [item.id for item in response.findings] == [finding.id]
    assert any(error.get("node") == "workflow" for error in response.errors)
    assert graph.configs[0]["configurable"]["thread_id"] == str(review.run_id)


async def test_persist_review_state_downgrades_incomplete_completed_runs() -> None:
    review = make_review()
    session = FakeAsyncSession(review)
    state = {
        "run_id": str(review.run_id),
        "status": "completed",
        "errors": [
            {
                "id": f"{review.run_id}:synthesis:error",
                "node": "synthesis",
                "code": "workflow_node_failed",
                "error_type": "RuntimeError",
            }
        ],
        "execution_traces": [],
    }

    response = await persist_review_state(session, review.run_id, state)  # type: ignore[arg-type]

    assert response.status == "failed"
    assert review.status == "failed"


async def test_persist_review_state_keeps_pending_approval_from_completing() -> None:
    review = make_review()
    session = FakeAsyncSession(review)
    state = {
        "run_id": str(review.run_id),
        "status": "completed",
        "approval_queue": [{"finding_id": "FND-unknown", "decision": "pending"}],
        "execution_traces": [],
    }

    response = await persist_review_state(session, review.run_id, state)  # type: ignore[arg-type]

    assert response.status == "awaiting_approval"


async def test_persist_review_state_allows_degraded_completion_with_specialist_errors() -> None:
    review = make_review()
    session = FakeAsyncSession(review)
    state = {
        "run_id": str(review.run_id),
        "status": "completed",
        "errors": [
            {
                "id": f"{review.run_id}:specialist_daylight:error",
                "node": "specialist_daylight",
                "agent": "daylight",
                "code": "specialist_failed",
                "error_type": "RuntimeError",
            }
        ],
        "execution_traces": [],
    }

    response = await persist_review_state(session, review.run_id, state)  # type: ignore[arg-type]

    assert response.status == "completed"

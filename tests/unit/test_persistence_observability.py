"""Unit tests for workflow persistence, trace retrieval, and log redaction."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.errors import ApplicationError
from app.core.logging import REDACTED, redact_sensitive_processor
from app.db.models import Review
from app.db.session import get_db
from app.main import app
from app.observability.tracing import deterministic_uuid, sanitize_error_message
from app.orchestration.graph import build_review_graph
from app.schemas.brief import StructuredBrief
from app.schemas.findings import AgentFinding, Recommendation
from app.schemas.synthesis import AgentDisagreement, ReviewSynthesis
from app.schemas.uncertainty import Uncertainty
from app.services.review_service import get_review
from app.services.runner import execute_review_run, persist_review_state
from app.services.trace_service import get_review_traces
from tests.unit.test_review_graph import (
    FakeBriefAnalyst,
    FakeDependencies,
    FakeSpecialist,
    FakeSynthesizer,
    FakeUncertaintyDetector,
    make_finding,
)

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "sample_plan.json"


class FakeAsyncSession:
    """In-memory async session tracking added ORM rows."""

    def __init__(self, review: Review | None = None) -> None:
        self.review = review
        self.added: list[Any] = []
        self.flushed = 0

    async def scalar(self, statement: Any) -> Review | None:
        return self.review

    def add(self, instance: Any) -> None:
        self.added.append(instance)

    async def flush(self) -> None:
        self.flushed += 1


def make_review(status: str = "queued") -> Review:
    now = datetime.now(UTC)
    plan_data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    return Review(
        id=uuid4(),
        run_id=uuid4(),
        status=status,
        original_brief=plan_data["brief"]["text"],
        plan_data=plan_data,
        created_at=now,
        updated_at=now,
        findings=[],
        traces=[],
    )


def _override_db(session: FakeAsyncSession):
    async def _get_fake_db():
        yield session

    return _get_fake_db


def test_redact_sensitive_processor_strips_secrets_prompts_and_reasoning() -> None:
    event = {
        "event": "llm_debug",
        "groq_api_key": "gsk_supersecretkey123456",
        "system_prompt": "hidden system prompt",
        "prompt": "raw user prompt",
        "messages": [{"role": "user", "content": "secret"}],
        "chain_of_thought": "internal reasoning",
        "reasoning": "private steps",
        "password": "db-password-value",
        "authorization": "Bearer abcdef123456789",
        "detail": "leaked gsk_inlineSecretValue999 and password=mysecret",
        "prompt_tokens": 120,
        "completion_tokens": 80,
        "total_tokens": 200,
        "prompt_version": "review-synthesis.v2",
    }

    cleaned = redact_sensitive_processor(None, "info", dict(event))

    assert cleaned["groq_api_key"] == REDACTED
    assert cleaned["system_prompt"] == REDACTED
    assert cleaned["prompt"] == REDACTED
    assert cleaned["messages"] == REDACTED
    assert cleaned["chain_of_thought"] == REDACTED
    assert cleaned["reasoning"] == REDACTED
    assert cleaned["password"] == REDACTED
    assert cleaned["authorization"] == REDACTED
    assert "gsk_inlineSecretValue999" not in str(cleaned["detail"])
    assert "mysecret" not in str(cleaned["detail"])
    assert cleaned["prompt_tokens"] == 120
    assert cleaned["completion_tokens"] == 80
    assert cleaned["total_tokens"] == 200
    assert cleaned["prompt_version"] == "review-synthesis.v2"


def test_deterministic_uuid_and_error_sanitization() -> None:
    run_a = uuid4()
    run_b = uuid4()
    assert deterministic_uuid(run_a, "trace:1") == deterministic_uuid(run_a, "trace:1")
    assert deterministic_uuid(run_a, "trace:1") != deterministic_uuid(run_b, "trace:1")

    sanitized = sanitize_error_message(
        "Failed with gsk_1234567890abcdef and Bearer token999999 prompt=secret " + ("x" * 700)
    )
    assert sanitized is not None
    assert "gsk_1234567890abcdef" not in sanitized
    assert "token999999" not in sanitized
    assert "prompt=secret" not in sanitized
    assert len(sanitized) <= 500


@pytest.mark.asyncio
async def test_persist_review_state_stores_all_stages_and_is_idempotent() -> None:
    review = make_review()
    session = FakeAsyncSession(review)
    structured_brief = StructuredBrief(original_brief=review.original_brief)
    uncertainty = Uncertainty(
        id="UNC-001",
        description="North direction missing.",
        type="missing_information",
        impact="high",
        confidence=0.9,
        clarification_question="Which direction is north?",
    )
    finding = AgentFinding(
        id="FND-DAY-001",
        agent="daylight",
        category="daylight",
        severity="high",
        title="Unconfirmed window orientation",
        claim="Window orientation cannot be confirmed without north metadata.",
        evidence_ids=["EV-daylight-001"],
        recommendation=Recommendation(
            title="Confirm north direction",
            description="Provide north_angle_deg before final glazing sign-off.",
            evidence_ids=["EV-daylight-001"],
        ),
        confidence=0.82,
        requires_human_approval=True,
        finding_type="potential_risk",
        grounding_status="supported",
    )
    disagreement = AgentDisagreement(
        id="DIS-001",
        description="Privacy vs daylight tradeoff.",
        finding_ids=["FND-DAY-001", "FND-PRV-001"],
        evidence_ids=["EV-daylight-001"],
        tradeoff="Privacy versus daylight.",
        alternatives=["Add louvers", "Keep glazing clear"],
        resolution_status="unresolved",
        resolution_summary="Client decision required.",
    )
    synthesis = ReviewSynthesis(
        summary="One high-severity finding requires human approval.",
        key_finding_ids=["FND-DAY-001"],
        combined_findings=[finding],
        prioritized_finding_ids=["FND-DAY-001"],
        disagreements=[disagreement],
        escalated_conflict_ids=["DIS-001"],
    )
    state: dict[str, Any] = {
        "run_id": str(review.run_id),
        "status": "awaiting_approval",
        "structured_brief": structured_brief.model_dump(mode="json"),
        "uncertainties": [uncertainty.model_dump(mode="json")],
        "clarification_questions": ["Which direction is north?"],
        "specialist_findings": [finding.model_dump(mode="json")],
        "agent_disagreements": [disagreement.model_dump(mode="json")],
        "synthesis": synthesis.model_dump(mode="json"),
        "approval_queue": [
            {
                "finding_id": finding.id,
                "decision": "pending",
                "finding": finding.model_dump(mode="json"),
            }
        ],
        "geometry_tool_calls": [
            {
                "id": f"{review.run_id}:tool:validate_plan_geometry",
                "tool": "validate_plan_geometry",
                "status": "completed",
                "latency_ms": 12,
                "created_at": datetime.now(UTC).isoformat(),
            }
        ],
        "execution_traces": [
            {
                "event_id": f"{review.run_id}:brief_analyst:started",
                "node": "brief_analyst",
                "status": "started",
                "latency_ms": 0,
                "created_at": datetime.now(UTC).isoformat(),
            },
            {
                "event_id": f"{review.run_id}:brief_analyst:completed",
                "node": "brief_analyst",
                "status": "completed",
                "latency_ms": 25,
                "created_at": datetime.now(UTC).isoformat(),
            },
        ],
        "errors": [],
    }

    first = await persist_review_state(session, review.run_id, state)  # type: ignore[arg-type]
    second = await persist_review_state(session, review.run_id, state)  # type: ignore[arg-type]

    assert first.status == "awaiting_approval"
    assert first.approval_status == "pending"
    assert first.structured_brief is not None
    assert first.uncertainties[0].id == "UNC-001"
    assert first.clarification_questions == ["Which direction is north?"]
    assert first.findings[0].id == "FND-DAY-001"
    assert first.agent_disagreements[0].id == "DIS-001"
    assert first.synthesis is not None
    assert first.synthesis.escalated_conflict_ids == ["DIS-001"]
    assert len(first.approvals) == 1
    assert first.approvals[0].decision == "pending"
    assert first.approvals[0].decided_at is None
    assert len(first.traces) == 3
    assert any(trace.tool_name == "validate_plan_geometry" for trace in first.traces)

    # Idempotency: re-persisting the same state creates zero duplicates.
    assert len(review.findings) == 1
    assert len(review.traces) == 3
    assert len(second.approvals) == 1


@pytest.mark.asyncio
async def test_execute_review_run_runs_graph_and_persists_outputs() -> None:
    review = make_review()
    session = FakeAsyncSession(review)
    finding = make_finding("daylight", "daylight", severity="high")
    deps = FakeDependencies(
        brief_analyst=FakeBriefAnalyst(),
        uncertainty_detector=FakeUncertaintyDetector(),
        specialists={"daylight": FakeSpecialist("daylight", finding, delay=0.0)},
        synthesizer=FakeSynthesizer(),
        geometry_tools={},
    )
    # Use validate_plan_geometry tool from orchestration adapter.
    from app.geometry import tools as geometry_tools
    from app.orchestration.geometry_tools import build_geometry_tools

    deps.geometry_tools = {
        tool.name: tool
        for tool in build_geometry_tools()
        if tool.name == geometry_tools.TOOL_VALIDATE_PLAN_GEOMETRY
    }
    graph = build_review_graph(dependencies=deps)

    response = await execute_review_run(
        session,  # type: ignore[arg-type]
        review.run_id,
        graph=graph,
    )

    assert response.status == "awaiting_approval"
    assert response.approval_status == "pending"
    assert response.structured_brief is not None
    assert response.synthesis is not None
    assert len(response.findings) == 1
    assert len(response.approvals) == 1
    assert response.approvals[0].decision == "pending"
    assert any(trace.tool_name == "validate_plan_geometry" for trace in response.traces)

    loaded = await get_review(session, review.run_id)  # type: ignore[arg-type]
    assert loaded.run_id == review.run_id
    assert loaded.synthesis is not None
    traces = await get_review_traces(session, review.run_id)  # type: ignore[arg-type]
    assert traces.run_id == review.run_id
    assert len(traces.traces) == len(response.traces)


@pytest.mark.asyncio
async def test_execute_review_run_rejects_nonexistent_review() -> None:
    session = FakeAsyncSession(review=None)
    with pytest.raises(ApplicationError) as exc_info:
        await execute_review_run(session, uuid4())  # type: ignore[arg-type]
    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "review_not_found"


def test_api_retrieves_persisted_review_and_traces() -> None:
    review = make_review(status="completed")
    review.structured_brief = StructuredBrief(original_brief=review.original_brief).model_dump(
        mode="json"
    )
    review.final_report = {
        "uncertainties": [
            {
                "id": "UNC-1",
                "description": "Missing north arrow.",
                "type": "missing_information",
                "impact": "high",
                "confidence": 0.9,
                "clarification_question": "Where is north?",
            }
        ],
        "clarification_questions": ["Where is north?"],
        "specialist_findings": [],
        "agent_disagreements": [],
        "synthesis": {"summary": "Persisted synthesis summary."},
        "errors": [],
    }
    session = FakeAsyncSession(review)
    headers = {"X-API-Key": get_settings().api_key}
    app.dependency_overrides[get_db] = _override_db(session)
    try:
        client = TestClient(app)
        review_resp = client.get(f"/v1/reviews/{review.run_id}", headers=headers)
        assert review_resp.status_code == 200
        body = review_resp.json()
        assert body["structured_brief"]["original_brief"] == review.original_brief
        assert body["uncertainties"][0]["id"] == "UNC-1"
        assert body["synthesis"]["summary"] == "Persisted synthesis summary."

        traces_resp = client.get(f"/v1/reviews/{review.run_id}/traces", headers=headers)
        assert traces_resp.status_code == 200
        assert traces_resp.json()["run_id"] == str(review.run_id)
        assert traces_resp.json()["traces"] == []
    finally:
        app.dependency_overrides.clear()


def test_api_traces_route_requires_api_key_and_handles_missing_review(monkeypatch) -> None:
    from app.core.config import Settings

    monkeypatch.setattr(
        "app.core.security.get_settings",
        lambda: Settings(api_key="test-api-key", api_key_required=True),
    )
    session = FakeAsyncSession(review=None)
    app.dependency_overrides[get_db] = _override_db(session)
    try:
        client = TestClient(app)
        unauthorized = client.get(f"/v1/reviews/{uuid4()}/traces")
        assert unauthorized.status_code == 401

        missing = client.get(
            f"/v1/reviews/{uuid4()}/traces",
            headers={"X-API-Key": "test-api-key"},
        )
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "review_not_found"
    finally:
        app.dependency_overrides.clear()

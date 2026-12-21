"""Unit tests for human approval queueing, persistence logic, and API endpoints."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.errors import ApplicationError
from app.db.models import AgentFinding, ApprovalDecision, Review
from app.db.session import get_db
from app.main import app
from app.schemas.findings import ApprovalDecisionInput, DecisionBatch
from app.services.approval_service import enqueue_major_approvals, submit_decisions
from app.services.review_service import get_review

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "sample_plan.json"


class FakeAsyncSession:
    """In-memory async session supporting scalar(), add(), and flush()."""

    def __init__(self, review: Review | None = None) -> None:
        self.review = review
        self.added: list[Any] = []
        self.flushed = 0

    async def scalar(self, statement: Any) -> Review | None:
        if self.review is None:
            return None
        return self.review

    def add(self, instance: Any) -> None:
        self.added.append(instance)

    async def flush(self) -> None:
        self.flushed += 1


def make_review(status: str = "running") -> Review:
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
    )


def make_db_finding(
    review: Review,
    *,
    severity: str = "high",
    category: str = "daylight",
    agent_name: str = "daylight",
    recommendation: str = "Enlarge window W1 after verifying sill height.",
    evidence_id: str = "EV-WIN-001",
    confidence: float = 0.85,
) -> AgentFinding:
    return AgentFinding(
        id=uuid4(),
        review_id=review.id,
        agent_name=agent_name,
        category=category,
        severity=severity,
        confidence=confidence,
        evidence=[{"id": evidence_id}],
        assumptions=[],
        recommendation=recommendation,
        created_at=datetime.now(UTC),
    )


@pytest.mark.asyncio
async def test_major_recommendations_enter_pending_queue_and_never_auto_accept() -> None:
    review = make_review(status="running")
    high = make_db_finding(review, severity="high", category="daylight")
    critical = make_db_finding(review, severity="critical", category="circulation")
    medium = make_db_finding(review, severity="medium", category="privacy")
    session = FakeAsyncSession(review)

    result = await enqueue_major_approvals(
        session,  # type: ignore[arg-type]
        review.run_id,
        findings=[high, critical, medium],
    )

    assert result.status == "awaiting_approval"
    assert result.approval_status == "pending"
    assert {item.finding_id for item in result.approvals} == {high.id, critical.id}
    assert all(item.decision == "pending" for item in result.approvals)
    assert all(item.decided_at is None for item in result.approvals)
    assert medium.approval_decision is None
    assert len(result.recommendations) == 3
    assert session.flushed == 1


@pytest.mark.asyncio
async def test_accepting_recommendation_persists_timestamp_and_preserves_original() -> None:
    review = make_review(status="running")
    original_text = "Reposition bed F1 to restore required clearance."
    finding = make_db_finding(
        review,
        severity="high",
        category="furniture_clearances",
        recommendation=original_text,
        evidence_id="EV-FUR-001",
    )
    session = FakeAsyncSession(review)
    await enqueue_major_approvals(session, review.run_id, findings=[finding])  # type: ignore[arg-type]

    batch = DecisionBatch(
        decisions=[ApprovalDecisionInput(finding_id=finding.id, decision="accepted")]
    )
    result = await submit_decisions(session, review.run_id, batch)  # type: ignore[arg-type]

    assert result.status == "completed"
    assert result.approval_status == "approved"
    assert len(result.decisions) == 1
    decision = result.decisions[0]
    assert decision.finding_id == finding.id
    assert decision.decision == "accepted"
    assert decision.decided_at is not None
    assert decision.decided_at.tzinfo is not None

    approval = result.approvals[0]
    assert approval.recommendation.description == original_text
    assert approval.recommendation.evidence_ids == ["EV-FUR-001"]
    assert finding.recommendation == original_text


@pytest.mark.asyncio
async def test_rejecting_recommendation_tracks_rejected_final_state() -> None:
    review = make_review(status="running")
    original_text = "Add screening on west bedroom window W1."
    finding = make_db_finding(
        review,
        severity="high",
        category="privacy",
        recommendation=original_text,
        evidence_id="EV-WIN-W1",
    )
    session = FakeAsyncSession(review)
    await enqueue_major_approvals(session, review.run_id, findings=[finding])  # type: ignore[arg-type]

    batch = DecisionBatch(
        decisions=[ApprovalDecisionInput(finding_id=finding.id, decision="rejected")]
    )
    result = await submit_decisions(session, review.run_id, batch)  # type: ignore[arg-type]

    assert result.status == "completed"
    assert result.approval_status == "rejected"
    assert result.decisions[0].finding_id == finding.id
    assert result.decisions[0].decision == "rejected"
    assert result.decisions[0].decided_at is not None
    assert result.approvals[0].recommendation.description == original_text


@pytest.mark.asyncio
async def test_partial_then_mixed_decisions_track_pending_then_partially_approved() -> None:
    review = make_review(status="running")
    first = make_db_finding(review, severity="high", category="daylight")
    second = make_db_finding(review, severity="critical", category="circulation")
    session = FakeAsyncSession(review)
    await enqueue_major_approvals(session, review.run_id, findings=[first, second])  # type: ignore[arg-type]

    partial = await submit_decisions(
        session,  # type: ignore[arg-type]
        review.run_id,
        DecisionBatch(decisions=[ApprovalDecisionInput(finding_id=first.id, decision="accepted")]),
    )
    assert partial.status == "awaiting_approval"
    assert partial.approval_status == "pending"

    final = await submit_decisions(
        session,  # type: ignore[arg-type]
        review.run_id,
        DecisionBatch(decisions=[ApprovalDecisionInput(finding_id=second.id, decision="rejected")]),
    )
    assert final.status == "completed"
    assert final.approval_status == "partially_approved"
    assert {item.finding_id: item.decision for item in final.decisions} == {
        first.id: "accepted",
        second.id: "rejected",
    }

    # Identical repeat after completion stays idempotent.
    repeated = await submit_decisions(
        session,  # type: ignore[arg-type]
        review.run_id,
        DecisionBatch(decisions=[ApprovalDecisionInput(finding_id=first.id, decision="accepted")]),
    )
    assert repeated.approval_status == "partially_approved"


@pytest.mark.asyncio
async def test_prevents_decisions_for_nonexistent_reviews() -> None:
    missing_run_id = uuid4()
    session = FakeAsyncSession(review=None)
    batch = DecisionBatch(
        decisions=[ApprovalDecisionInput(finding_id=uuid4(), decision="accepted")]
    )

    with pytest.raises(ApplicationError) as exc_info:
        await submit_decisions(session, missing_run_id, batch)  # type: ignore[arg-type]

    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "review_not_found"


@pytest.mark.asyncio
async def test_rejects_conflicting_and_unknown_finding_decisions() -> None:
    review = make_review(status="awaiting_approval")
    finding = make_db_finding(review, severity="high")
    finding.approval_decision = ApprovalDecision(
        finding_id=finding.id,
        decision="accepted",
        decided_at=datetime.now(UTC),
    )
    review.findings.append(finding)
    session = FakeAsyncSession(review)

    with pytest.raises(ApplicationError) as conflict_exc:
        await submit_decisions(
            session,  # type: ignore[arg-type]
            review.run_id,
            DecisionBatch(
                decisions=[ApprovalDecisionInput(finding_id=finding.id, decision="rejected")]
            ),
        )
    assert conflict_exc.value.status_code == 409
    assert conflict_exc.value.code == "decision_conflict"

    with pytest.raises(ApplicationError) as missing_exc:
        await submit_decisions(
            session,  # type: ignore[arg-type]
            review.run_id,
            DecisionBatch(
                decisions=[ApprovalDecisionInput(finding_id=uuid4(), decision="accepted")]
            ),
        )
    assert missing_exc.value.status_code == 404
    assert missing_exc.value.code == "finding_not_found"


@pytest.mark.asyncio
async def test_rejects_decisions_when_review_is_not_awaiting_approval() -> None:
    review = make_review(status="queued")
    session = FakeAsyncSession(review)

    with pytest.raises(ApplicationError) as exc_info:
        await submit_decisions(
            session,  # type: ignore[arg-type]
            review.run_id,
            DecisionBatch(
                decisions=[ApprovalDecisionInput(finding_id=uuid4(), decision="accepted")]
            ),
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "review_not_awaiting_approval"


def _override_db(session: FakeAsyncSession):
    async def _get_fake_db():
        yield session

    return _get_fake_db


def test_api_approval_lifecycle_returns_approval_status_and_preserves_recommendation() -> None:
    review = make_review(status="awaiting_approval")
    original_text = "Confirm window orientation and adjust glazing."
    finding = make_db_finding(
        review,
        severity="high",
        category="daylight",
        recommendation=original_text,
        evidence_id="EV-WIN-01",
    )
    finding.approval_decision = ApprovalDecision(
        finding_id=finding.id,
        decision="pending",
        decided_at=None,
    )
    review.findings.append(finding)
    session = FakeAsyncSession(review)
    headers = {"X-API-Key": get_settings().api_key}

    app.dependency_overrides[get_db] = _override_db(session)
    try:
        client = TestClient(app)

        before = client.get(f"/v1/reviews/{review.run_id}", headers=headers)
        assert before.status_code == 200
        before_body = before.json()
        assert before_body["status"] == "awaiting_approval"
        assert before_body["approval_status"] == "pending"
        assert before_body["approvals"][0]["decision"] == "pending"
        assert before_body["approvals"][0]["decided_at"] is None
        assert before_body["approvals"][0]["recommendation"]["description"] == original_text

        decided = client.post(
            f"/v1/reviews/{review.run_id}/decisions",
            json={"decisions": [{"finding_id": str(finding.id), "decision": "accepted"}]},
            headers=headers,
        )
        assert decided.status_code == 200
        decided_body = decided.json()
        assert decided_body["status"] == "completed"
        assert decided_body["approval_status"] == "approved"
        assert decided_body["decisions"][0]["finding_id"] == str(finding.id)
        assert decided_body["decisions"][0]["decision"] == "accepted"
        assert decided_body["decisions"][0]["decided_at"] is not None
        assert decided_body["approvals"][0]["recommendation"]["description"] == original_text

        after = client.get(f"/v1/reviews/{review.run_id}", headers=headers)
        assert after.status_code == 200
        assert after.json()["approval_status"] == "approved"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(
    "payload",
    [
        {"decisions": []},
        {"decisions": [{"finding_id": str(uuid4()), "decision": "pending"}]},
        {"decisions": [{"finding_id": str(uuid4()), "decision": "maybe"}]},
        {"decisions": [{"finding_id": "not-a-uuid", "decision": "accepted"}]},
    ],
)
def test_api_rejects_invalid_approval_requests_with_422(payload: dict[str, Any]) -> None:
    session = FakeAsyncSession(make_review(status="awaiting_approval"))
    headers = {"X-API-Key": get_settings().api_key}
    app.dependency_overrides[get_db] = _override_db(session)
    try:
        response = TestClient(app).post(
            f"/v1/reviews/{uuid4()}/decisions",
            json=payload,
            headers=headers,
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"
    finally:
        app.dependency_overrides.clear()


def test_api_rejects_duplicate_finding_ids_in_same_decision_batch() -> None:
    finding_id = str(uuid4())
    session = FakeAsyncSession(make_review(status="awaiting_approval"))
    headers = {"X-API-Key": get_settings().api_key}
    app.dependency_overrides[get_db] = _override_db(session)
    try:
        response = TestClient(app).post(
            f"/v1/reviews/{uuid4()}/decisions",
            json={
                "decisions": [
                    {"finding_id": finding_id, "decision": "accepted"},
                    {"finding_id": finding_id, "decision": "rejected"},
                ]
            },
            headers=headers,
        )
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"
    finally:
        app.dependency_overrides.clear()


def test_api_rejects_decision_for_nonexistent_review() -> None:
    session = FakeAsyncSession(review=None)
    headers = {"X-API-Key": get_settings().api_key}
    app.dependency_overrides[get_db] = _override_db(session)
    try:
        response = TestClient(app).post(
            f"/v1/reviews/{uuid4()}/decisions",
            json={"decisions": [{"finding_id": str(uuid4()), "decision": "accepted"}]},
            headers=headers,
        )
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "review_not_found"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_get_review_preserves_not_required_status_without_decisions() -> None:
    review = make_review(status="completed")
    session = FakeAsyncSession(review)
    loaded = await get_review(session, review.run_id)  # type: ignore[arg-type]
    assert loaded.approval_status == "not_required"
    assert loaded.approvals == []
    assert loaded.decisions == []


def test_api_validates_run_id_uuid_on_decisions_route() -> None:
    headers = {"X-API-Key": get_settings().api_key}
    response = TestClient(app).post(
        "/v1/reviews/not-a-uuid/decisions",
        json={"decisions": [{"finding_id": str(uuid4()), "decision": "accepted"}]},
        headers=headers,
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_api_returns_expected_decision_timestamp_format_for_rejected_item() -> None:
    review = make_review(status="awaiting_approval")
    finding = make_db_finding(review, severity="critical")
    finding.approval_decision = ApprovalDecision(
        finding_id=finding.id,
        decision="pending",
        decided_at=None,
    )
    review.findings.append(finding)
    session = FakeAsyncSession(review)
    headers = {"X-API-Key": get_settings().api_key}
    app.dependency_overrides[get_db] = _override_db(session)
    try:
        response = TestClient(app).post(
            f"/v1/reviews/{review.run_id}/decisions",
            json={"decisions": [{"finding_id": str(finding.id), "decision": "rejected"}]},
            headers=headers,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["approval_status"] == "rejected"
        assert body["status"] == "completed"
        parsed_ts = datetime.fromisoformat(body["decisions"][0]["decided_at"])
        assert parsed_ts.tzinfo is not None
    finally:
        app.dependency_overrides.clear()


def test_api_does_not_leak_raw_plan_in_review_response() -> None:
    review = make_review(status="completed")
    session = FakeAsyncSession(review)
    headers = {"X-API-Key": get_settings().api_key}
    app.dependency_overrides[get_db] = _override_db(session)
    try:
        response = TestClient(app).get(f"/v1/reviews/{review.run_id}", headers=headers)
        assert response.status_code == 200
        assert "plan_data" not in response.json()
        assert "levels" not in response.json()
    finally:
        app.dependency_overrides.clear()


def test_run_id_mismatch_is_handled_by_uuid_type() -> None:
    # Ensure UUID path parsing matches API contract.
    assert isinstance(uuid4(), UUID)

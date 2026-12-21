"""HTTP contract tests for review submission and API documentation."""

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings
from app.core.security import require_api_key
from app.main import app
from app.schemas.review import ReviewResponse


def test_business_routes_require_api_key(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.core.security.get_settings",
        lambda: Settings(api_key="test-api-key", api_key_required=True),
    )
    client = TestClient(app)

    response = client.get(f"/v1/reviews/{uuid4()}")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "missing_api_key"


async def test_api_key_check_can_be_disabled(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.core.security.get_settings",
        lambda: Settings(api_key="test-api-key", api_key_required=False),
    )

    await require_api_key(None)


def test_invalid_plan_returns_consistent_validation_error() -> None:
    client = TestClient(app)
    response = client.post(
        "/v1/reviews",
        json={"schema_version": "unsupported"},
        headers={"X-API-Key": get_settings().api_key},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_plan"
    assert response.json()["error"]["details"]


def test_review_submission_accepts_json_and_json_file(monkeypatch) -> None:
    run_id = uuid4()
    now = datetime.now(UTC)

    async def fake_create_review(session, plan):
        assert plan.project.id == "demo-apartment"
        return ReviewResponse(
            run_id=run_id,
            status="queued",
            created_at=now,
            updated_at=now,
            client_brief=plan.brief,
        )

    monkeypatch.setattr("app.api.v1.reviews.create_review", fake_create_review)
    client = TestClient(app)
    headers = {"X-API-Key": get_settings().api_key}
    plan_path = Path(__file__).parents[1] / "fixtures" / "sample_plan.json"

    json_response = client.post(
        "/v1/reviews",
        json={
            "schema_version": "1.0",
            "project": {"id": "demo-apartment", "name": "Test apartment"},
            "brief": {"text": "A test apartment"},
            "levels": [
                {
                    "id": "L1",
                    "rooms": [
                        {
                            "id": "room-1",
                            "name": "Living",
                            "type": "living",
                            "polygon": [[0, 0], [4, 0], [4, 4], [0, 4]],
                        }
                    ],
                }
            ],
        },
        headers=headers,
    )

    file_response = client.post(
        "/v1/reviews",
        files={
            "file": (
                "plan.json",
                plan_path.read_bytes(),
                "application/json",
            )
        },
        headers=headers,
    )

    assert json_response.status_code == 202
    assert json_response.json()["run_id"] == str(run_id)
    assert file_response.status_code == 202


def test_get_review_route_returns_service_response(monkeypatch) -> None:
    run_id = uuid4()
    now = datetime.now(UTC)

    async def fake_get_review(session, requested_run_id):
        assert requested_run_id == run_id
        return ReviewResponse(
            run_id=run_id,
            status="queued",
            created_at=now,
            updated_at=now,
            client_brief={"text": "A test apartment"},
        )

    monkeypatch.setattr("app.api.v1.reviews.get_review", fake_get_review)
    response = TestClient(app).get(
        f"/v1/reviews/{run_id}",
        headers={"X-API-Key": get_settings().api_key},
    )

    assert response.status_code == 200
    assert response.json()["run_id"] == str(run_id)


def test_decision_route_validates_and_delegates_request(monkeypatch) -> None:
    run_id = uuid4()
    finding_id = uuid4()
    now = datetime.now(UTC)

    async def fake_submit_decisions(session, requested_run_id, batch):
        assert requested_run_id == run_id
        assert batch.decisions[0].finding_id == finding_id
        return ReviewResponse(
            run_id=run_id,
            status="awaiting_approval",
            created_at=now,
            updated_at=now,
            client_brief={"text": "A test apartment"},
        )

    monkeypatch.setattr("app.api.v1.approvals.submit_decisions", fake_submit_decisions)
    response = TestClient(app).post(
        f"/v1/reviews/{run_id}/decisions",
        json={"decisions": [{"finding_id": str(finding_id), "decision": "accepted"}]},
        headers={"X-API-Key": get_settings().api_key},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "awaiting_approval"


def test_swagger_documents_plan_upload_and_review_routes() -> None:
    schema = app.openapi()
    paths = schema["paths"]

    assert "/v1/reviews" in paths
    assert "/v1/reviews/{run_id}" in paths
    assert "/v1/reviews/{run_id}/decisions" in paths
    content = paths["/v1/reviews"]["post"]["requestBody"]["content"]
    assert "application/json" in content
    assert "multipart/form-data" in content

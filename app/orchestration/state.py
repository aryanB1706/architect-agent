"""Typed, checkpoint-safe state and reducers for the review workflow."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, TypedDict
from uuid import UUID

from app.schemas.plan import ApartmentPlan


def merge_records(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Merge state records by stable id so resumed nodes do not duplicate output."""
    merged = list(existing)
    known = {
        str(item.get("id") or item.get("event_id"))
        for item in existing
        if item.get("id") is not None or item.get("event_id") is not None
    }
    for item in incoming:
        record_id = item.get("id") or item.get("event_id")
        if record_id is None or str(record_id) not in known:
            merged.append(item)
            if record_id is not None:
                known.add(str(record_id))
    return merged


class ReviewState(TypedDict, total=False):
    """JSON-serializable shared state; no database sessions or arbitrary objects."""

    run_id: str
    original_brief: str
    client_brief: dict[str, Any]
    structured_brief: dict[str, Any]
    plan_geometry: dict[str, Any]
    uncertainties: list[dict[str, Any]]
    clarification_questions: list[str]
    specialist_findings: Annotated[list[dict[str, Any]], merge_records]
    agent_disagreements: Annotated[list[dict[str, Any]], merge_records]
    synthesis: dict[str, Any]
    approval_queue: list[dict[str, Any]]
    status: str
    errors: Annotated[list[dict[str, Any]], merge_records]
    execution_traces: Annotated[list[dict[str, Any]], merge_records]
    plan_validation: dict[str, Any]
    geometry_tool_calls: Annotated[list[dict[str, Any]], merge_records]


def create_initial_review_state(
    run_id: UUID | str,
    plan: ApartmentPlan | Mapping[str, Any],
) -> ReviewState:
    """Build a validated initial state from a plan and its unique run identifier."""
    parsed_plan = plan if isinstance(plan, ApartmentPlan) else ApartmentPlan.model_validate(plan)
    normalized_run_id = str(UUID(str(run_id)))
    return ReviewState(
        run_id=normalized_run_id,
        original_brief=parsed_plan.brief.text,
        client_brief=parsed_plan.brief.model_dump(mode="json"),
        plan_geometry=parsed_plan.model_dump(mode="json"),
        uncertainties=[],
        clarification_questions=[],
        specialist_findings=[],
        agent_disagreements=[],
        synthesis={},
        approval_queue=[],
        status="queued",
        errors=[],
        execution_traces=[],
        plan_validation={},
        geometry_tool_calls=[],
    )


def review_config(run_id: UUID | str) -> dict[str, dict[str, str]]:
    """Return LangGraph configuration using the review run ID as thread_id."""
    return {"configurable": {"thread_id": str(UUID(str(run_id)))}}

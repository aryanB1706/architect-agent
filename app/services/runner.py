"""Workflow execution and PostgreSQL persistence boundary."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from langgraph.pregel import Pregel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApplicationError
from app.db.models import utcnow
from app.db.repositories import (
    get_review_with_details,
    sync_approval_queue,
    upsert_agent_findings,
    upsert_agent_traces,
)
from app.observability.tracing import (
    log_agent_event,
    log_final_synthesis,
    log_workflow_status,
)
from app.orchestration.graph import build_review_graph, run_review
from app.orchestration.nodes import GraphDependencies
from app.orchestration.state import ReviewState, create_initial_review_state, merge_records
from app.schemas.review import ReviewResponse
from app.services.review_service import to_review_response

_ALLOWED_STATUSES = frozenset(
    {"queued", "running", "awaiting_approval", "completed", "failed", "cancelled", "expired"}
)

# Errors from these nodes mean the run never produced a trustworthy final result.
_FATAL_ERROR_NODES = frozenset(
    {
        "workflow",
        "brief_analyst",
        "uncertainty_detection",
        "plan_validation",
        "synthesis",
        "human_approval_queue",
        "await_human_approval",
    }
)


def _resolve_persisted_status(
    status: str,
    errors: list[Any],
    approval_queue: list[Any],
) -> str:
    """Never persist an incomplete run as completed."""
    if status != "completed":
        return status
    for error in errors:
        if isinstance(error, Mapping) and str(error.get("node") or "") in _FATAL_ERROR_NODES:
            return "failed"
    if any(
        isinstance(item, Mapping) and item.get("decision") == "pending" for item in approval_queue
    ):
        return "awaiting_approval"
    return status


async def persist_review_state(
    session: AsyncSession,
    run_id: UUID,
    state: Mapping[str, Any],
) -> ReviewResponse:
    """Persist every workflow stage result, queue item, decision, and trace idempotently."""
    review = await get_review_with_details(session, run_id, for_update=True)
    if review is None:
        raise ApplicationError(
            "review_not_found",
            "No review exists for the supplied run_id",
            404,
            run_id=run_id,
        )

    raw_errors = list(state.get("errors") or [])
    raw_approval_queue = list(state.get("approval_queue") or [])
    raw_status = str(state.get("status") or review.status)
    status = raw_status if raw_status in _ALLOWED_STATUSES else "failed"
    review.status = _resolve_persisted_status(status, raw_errors, raw_approval_queue)

    structured_brief = state.get("structured_brief")
    if isinstance(structured_brief, Mapping) and structured_brief:
        review.structured_brief = dict(structured_brief)

    raw_findings = list(state.get("specialist_findings") or [])
    raw_disagreements = list(state.get("agent_disagreements") or [])
    raw_uncertainties = list(state.get("uncertainties") or [])
    raw_questions = list(state.get("clarification_questions") or [])
    raw_synthesis = state.get("synthesis")
    raw_validation = state.get("plan_validation")
    raw_tool_calls = list(state.get("geometry_tool_calls") or [])
    raw_traces = list(state.get("execution_traces") or [])

    existing_report = dict(review.final_report) if isinstance(review.final_report, Mapping) else {}
    review.final_report = {
        **existing_report,
        "uncertainties": raw_uncertainties,
        "clarification_questions": raw_questions,
        "plan_validation": dict(raw_validation) if isinstance(raw_validation, Mapping) else {},
        "specialist_findings": raw_findings,
        "agent_disagreements": raw_disagreements,
        "synthesis": dict(raw_synthesis) if isinstance(raw_synthesis, Mapping) else None,
        "geometry_tool_calls": raw_tool_calls,
        "errors": raw_errors,
    }

    findings_map = await upsert_agent_findings(session, review, raw_findings)
    pending_count = await sync_approval_queue(session, review, raw_approval_queue, findings_map)
    await upsert_agent_traces(session, review, raw_traces, raw_tool_calls)
    review.updated_at = utcnow()
    await session.flush()

    if isinstance(raw_synthesis, Mapping) and raw_synthesis:
        log_final_synthesis(
            run_id=run_id,
            duplicate_group_count=len(raw_synthesis.get("duplicate_groups") or []),
            disagreement_count=len(raw_synthesis.get("disagreements") or []),
            escalated_conflict_count=len(raw_synthesis.get("escalated_conflict_ids") or []),
            recommendation_count=len(raw_synthesis.get("recommendations") or []),
            clarification_count=len(raw_synthesis.get("findings_requiring_clarification") or []),
            low_confidence_count=len(raw_synthesis.get("low_confidence_finding_ids") or []),
        )

    log_workflow_status(
        run_id=run_id,
        status=review.status,
        finding_count=len(raw_findings),
        error_count=len(raw_errors),
        pending_approval_count=pending_count,
        trace_count=len(review.traces),
    )
    return to_review_response(review)


async def execute_review_run(
    session: AsyncSession,
    run_id: UUID,
    *,
    graph: Pregel[ReviewState, Any, ReviewState, ReviewState] | None = None,
    dependencies: GraphDependencies | None = None,
) -> ReviewResponse:
    """Execute the multi-agent workflow for a queued review and persist all outputs."""
    review = await get_review_with_details(session, run_id, for_update=True)
    if review is None:
        raise ApplicationError(
            "review_not_found",
            "No review exists for the supplied run_id",
            404,
            run_id=run_id,
        )

    review.status = "running"
    review.updated_at = utcnow()
    await session.flush()
    log_agent_event(
        run_id=run_id,
        agent_name="workflow",
        step_name="review_run",
        status="started",
    )

    compiled = graph or build_review_graph(dependencies=dependencies)
    initial_state = create_initial_review_state(run_id, review.plan_data)

    try:
        final_state = await run_review(compiled, initial_state)
    except Exception as exc:
        error_code = exc.code if isinstance(exc, ApplicationError) else "workflow_execution_failed"
        now = utcnow()
        partial = await _recover_partial_state(compiled, run_id)
        failed_state: dict[str, Any] = {
            **initial_state,
            **partial,
            "status": "failed",
            "errors": merge_records(
                list(partial.get("errors") or []),
                [
                    {
                        "id": f"{run_id}:workflow:error",
                        "node": "workflow",
                        "code": error_code,
                        "error_type": type(exc).__name__,
                    }
                ],
            ),
            "execution_traces": merge_records(
                list(partial.get("execution_traces") or []),
                [
                    {
                        "event_id": f"{run_id}:workflow:failed",
                        "node": "workflow",
                        "status": "failed",
                        "created_at": now.isoformat(),
                        "error_code": error_code,
                    }
                ],
            ),
        }
        log_agent_event(
            run_id=run_id,
            agent_name="workflow",
            step_name="review_run",
            status="failed",
            error_code=error_code,
        )
        return await persist_review_state(session, run_id, failed_state)

    return await persist_review_state(session, run_id, final_state)


async def _recover_partial_state(
    compiled: Pregel[ReviewState, Any, ReviewState, ReviewState],
    run_id: UUID,
) -> dict[str, Any]:
    """Recover checkpointed intermediate results after an unexpected graph failure."""
    try:
        snapshot = await compiled.aget_state({"configurable": {"thread_id": str(run_id)}})
    except Exception:
        return {}
    values = getattr(snapshot, "values", None)
    return dict(values) if isinstance(values, Mapping) else {}

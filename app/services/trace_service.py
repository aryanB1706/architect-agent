"""Query persisted execution traces for a review run."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApplicationError
from app.db.repositories import get_review_with_details
from app.schemas.trace import ExecutionTraceEvent, TraceListResponse


async def get_review_traces(session: AsyncSession, run_id: UUID) -> TraceListResponse:
    """Return chronological sanitized trace events for a persisted review."""
    review = await get_review_with_details(session, run_id)
    if review is None:
        raise ApplicationError(
            "review_not_found",
            "No review exists for the supplied run_id",
            404,
            run_id=run_id,
        )
    events = [
        ExecutionTraceEvent(
            id=trace.id,
            agent_name=trace.agent_name,
            step_name=trace.step_name,
            tool_name=trace.tool_name,
            status=trace.status,
            latency_ms=trace.latency_ms,
            error_message=trace.error_message,
            created_at=trace.created_at,
        )
        for trace in sorted(review.traces, key=lambda item: (item.created_at, str(item.id)))
    ]
    return TraceListResponse(run_id=review.run_id, status=review.status, traces=events)

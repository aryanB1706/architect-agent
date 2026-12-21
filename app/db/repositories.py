"""Repository functions for review, finding, approval, and trace persistence."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import AgentFinding, AgentTrace, ApprovalDecision, Review, utcnow
from app.observability.tracing import deterministic_uuid, sanitize_error_message


async def get_review_with_details(
    session: AsyncSession,
    run_id: UUID,
    *,
    for_update: bool = False,
) -> Review | None:
    """Load a review along with its findings, approval decisions, and execution traces."""
    statement = (
        select(Review)
        .options(
            selectinload(Review.findings).selectinload(AgentFinding.approval_decision),
            selectinload(Review.traces),
        )
        .where(Review.run_id == run_id)
    )
    if for_update:
        statement = statement.with_for_update()
    return await session.scalar(statement)


async def upsert_agent_findings(
    session: AsyncSession,
    review: Review,
    raw_findings: Sequence[Mapping[str, Any]],
) -> dict[str, AgentFinding]:
    """Persist specialist findings idempotently using deterministic per-run UUIDs."""
    by_db_id: dict[UUID, AgentFinding] = {item.id: item for item in review.findings}
    by_external_id: dict[str, AgentFinding] = {}

    for raw in raw_findings:
        external_id = str(raw.get("id") or "")
        if not external_id:
            continue
        db_id = deterministic_uuid(review.run_id, f"finding:{external_id}")
        existing = by_db_id.get(db_id)

        evidence_ids = [str(ev) for ev in raw.get("evidence_ids", [])]
        evidence_payload: list[dict[str, Any]] = [
            {
                "id": ev_id,
                "external_finding_id": external_id,
            }
            for ev_id in evidence_ids
        ]
        recommendation_obj = raw.get("recommendation")
        if isinstance(recommendation_obj, Mapping):
            rec_text = str(recommendation_obj.get("description") or recommendation_obj.get("title"))
        else:
            rec_text = str(recommendation_obj or "")

        assumptions = [str(item) for item in raw.get("assumptions", [])]
        severity = str(raw.get("severity") or "medium")
        confidence = float(raw.get("confidence", 0.0))
        agent_name = str(raw.get("agent") or "unknown")[:64]
        category = str(raw.get("category") or "unknown")[:64]

        if existing is not None:
            existing.agent_name = agent_name
            existing.category = category
            existing.severity = severity
            existing.confidence = confidence
            existing.evidence = evidence_payload
            existing.assumptions = assumptions
            existing.recommendation = rec_text
            by_external_id[external_id] = existing
        else:
            finding = AgentFinding(
                id=db_id,
                review_id=review.id,
                agent_name=agent_name,
                category=category,
                severity=severity,
                confidence=confidence,
                evidence=evidence_payload,
                assumptions=assumptions,
                recommendation=rec_text,
            )
            # Mark the relationship as loaded so response serialization never lazy-loads.
            finding.approval_decision = None
            session.add(finding)
            review.findings.append(finding)
            by_db_id[db_id] = finding
            by_external_id[external_id] = finding

    return by_external_id


async def sync_approval_queue(
    session: AsyncSession,
    review: Review,
    approval_queue: Sequence[Mapping[str, Any]],
    findings_by_external_id: Mapping[str, AgentFinding],
) -> int:
    """Persist pending approval queue entries without ever auto-accepting recommendations."""
    pending_count = 0
    for item in approval_queue:
        external_id = str(item.get("finding_id") or "")
        finding = findings_by_external_id.get(external_id)
        if finding is None:
            continue
        decision_value = str(item.get("decision") or "pending")
        if decision_value not in {"pending", "accepted", "rejected"}:
            decision_value = "pending"

        existing = finding.approval_decision
        if existing is None:
            decision = ApprovalDecision(
                finding_id=finding.id,
                decision=decision_value,
                decided_at=utcnow() if decision_value in {"accepted", "rejected"} else None,
            )
            session.add(decision)
            finding.approval_decision = decision
            if decision_value == "pending":
                pending_count += 1
        elif existing.decision == "pending" and decision_value in {"accepted", "rejected"}:
            existing.decision = decision_value
            existing.decided_at = utcnow()
        elif existing.decision == "pending":
            pending_count += 1

    return pending_count


async def upsert_agent_traces(
    session: AsyncSession,
    review: Review,
    trace_events: Sequence[Mapping[str, Any]],
    tool_calls: Sequence[Mapping[str, Any]] = (),
) -> int:
    """Persist sanitized node trace events and explicit tool call traces idempotently."""
    existing_ids = {item.id for item in review.traces}
    added = 0

    for event in trace_events:
        event_id = str(event.get("event_id") or event.get("id") or "")
        if not event_id:
            continue
        trace_id = deterministic_uuid(review.run_id, f"trace:{event_id}")
        if trace_id in existing_ids:
            continue
        status = str(event.get("status") or "completed")
        if status not in {"started", "completed", "failed"}:
            status = "completed"
        node_name = str(event.get("node") or event.get("agent_name") or "workflow")[:64]
        step_name = str(event.get("step_name") or node_name)[:128]
        tool_name_raw = event.get("tool_name")
        tool_name = str(tool_name_raw)[:128] if tool_name_raw else None
        latency_raw = event.get("latency_ms")
        latency_ms = max(0, int(latency_raw)) if isinstance(latency_raw, (int, float)) else None
        error_code = event.get("error_code") or event.get("error_message")
        error_message = sanitize_error_message(str(error_code)) if error_code else None
        created_at = _parse_timestamp(event.get("created_at"))

        trace = AgentTrace(
            id=trace_id,
            review_id=review.id,
            agent_name=node_name,
            step_name=step_name,
            tool_name=tool_name,
            status=status,
            latency_ms=latency_ms,
            error_message=error_message,
            created_at=created_at,
        )
        session.add(trace)
        review.traces.append(trace)
        existing_ids.add(trace_id)
        added += 1

    for call in tool_calls:
        call_id = str(call.get("id") or call.get("tool") or "")
        if not call_id:
            continue
        trace_id = deterministic_uuid(review.run_id, f"tool:{call_id}")
        if trace_id in existing_ids:
            continue
        tool_name = str(call.get("tool") or "geometry_tool")[:128]
        status = str(call.get("status") or "completed")
        if status not in {"started", "completed", "failed"}:
            status = "completed"
        latency_raw = call.get("latency_ms")
        latency_ms = max(0, int(latency_raw)) if isinstance(latency_raw, (int, float)) else None
        error_message = (
            sanitize_error_message(str(call.get("error_code"))) if call.get("error_code") else None
        )
        trace = AgentTrace(
            id=trace_id,
            review_id=review.id,
            agent_name="plan_validation",
            step_name=f"tool:{tool_name}",
            tool_name=tool_name,
            status=status,
            latency_ms=latency_ms,
            error_message=error_message,
            created_at=_parse_timestamp(call.get("created_at")),
        )
        session.add(trace)
        review.traces.append(trace)
        existing_ids.add(trace_id)
        added += 1

    return added


def _parse_timestamp(value: Any) -> datetime:
    """Parse an ISO-8601 timestamp into a timezone-aware UTC datetime."""
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
        except ValueError:
            pass
    return utcnow()

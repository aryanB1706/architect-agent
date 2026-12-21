"""Structured run events, deterministic trace IDs, timing, and safe error capture."""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from uuid import UUID

import structlog

logger = structlog.get_logger("app.observability")

_TRACE_NAMESPACE = uuid.UUID("8f53f640-7f09-4e64-b5e2-3d1d9a4db019")
_MAX_ERROR_LENGTH = 500
_REDACTED = "[REDACTED]"

_GROQ_KEY_RE = re.compile(r"\bgsk_[A-Za-z0-9_-]{8,}\b")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_KV_SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|password|secret|token|authorization|system[_-]?prompt|prompt|reasoning|chain[_-]?of[_-]?thought)\s*([:=])\s*([^\s,;]+)"
)


def deterministic_uuid(run_id: UUID | str, key: str) -> UUID:
    """Derive a stable UUID per (run_id, key) for idempotent persistence on resume/retry."""
    return uuid.uuid5(_TRACE_NAMESPACE, f"{UUID(str(run_id))}:{key}")


def sanitize_error_message(
    message: str | None,
    *,
    extra_secrets: Sequence[str] = (),
) -> str | None:
    """Strip credentials, prompts, reasoning tags, and cap length before persistence."""
    if not message:
        return None
    cleaned = _GROQ_KEY_RE.sub(_REDACTED, message)
    cleaned = _BEARER_RE.sub(f"Bearer {_REDACTED}", cleaned)
    cleaned = _KV_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{_REDACTED}", cleaned)
    for secret in extra_secrets:
        if secret and len(secret) >= 6:
            cleaned = cleaned.replace(secret, _REDACTED)
    return cleaned[:_MAX_ERROR_LENGTH]


def log_agent_event(
    *,
    run_id: str | UUID | None,
    agent_name: str,
    step_name: str,
    status: str,
    latency_ms: int | None = None,
    error_code: str | None = None,
    tool_name: str | None = None,
) -> None:
    """Emit a safe structured log for an agent step or tool execution."""
    fields: dict[str, object] = {
        "run_id": str(run_id) if run_id is not None else None,
        "agent_name": agent_name,
        "step_name": step_name,
        "status": status,
    }
    if tool_name is not None:
        fields["tool_name"] = tool_name
    if latency_ms is not None:
        fields["latency_ms"] = max(0, latency_ms)
    if error_code is not None:
        fields["error_code"] = error_code

    if status == "failed":
        logger.error("agent_step_failed", **fields)
    else:
        logger.info(f"agent_step_{status}", **fields)


def log_workflow_status(
    *,
    run_id: str | UUID,
    status: str,
    finding_count: int = 0,
    error_count: int = 0,
    pending_approval_count: int = 0,
    trace_count: int = 0,
) -> None:
    """Emit a safe structured log summarizing workflow state transitions."""
    logger.info(
        "workflow_status_persisted",
        run_id=str(run_id),
        status=status,
        finding_count=finding_count,
        error_count=error_count,
        pending_approval_count=pending_approval_count,
        trace_count=trace_count,
    )


def log_final_synthesis(
    *,
    run_id: str | UUID,
    duplicate_group_count: int,
    disagreement_count: int,
    escalated_conflict_count: int,
    recommendation_count: int,
    clarification_count: int,
    low_confidence_count: int,
) -> None:
    """Emit safe synthesis summary metrics without exposing prompts or reasoning."""
    logger.info(
        "final_synthesis_persisted",
        run_id=str(run_id),
        duplicate_group_count=duplicate_group_count,
        disagreement_count=disagreement_count,
        escalated_conflict_count=escalated_conflict_count,
        recommendation_count=recommendation_count,
        clarification_count=clarification_count,
        low_confidence_count=low_confidence_count,
    )

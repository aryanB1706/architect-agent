"""Execution trace event models and latency accounting."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.schemas.base import Schema

TraceStatus = Literal["started", "completed", "failed"]


class ExecutionTraceEvent(Schema):
    """Sanitized persisted trace event emitted by a workflow node or tool call."""

    id: UUID
    agent_name: str = Field(min_length=1, max_length=64)
    step_name: str = Field(min_length=1, max_length=128)
    tool_name: str | None = Field(default=None, max_length=128)
    status: TraceStatus
    latency_ms: int | None = Field(default=None, ge=0)
    error_message: str | None = Field(default=None, max_length=1000)
    created_at: datetime


class TraceListResponse(Schema):
    """Chronological list of persisted trace events for a review run."""

    run_id: UUID
    status: str
    traces: list[ExecutionTraceEvent] = Field(default_factory=list)

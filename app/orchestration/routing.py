"""Conditional routing for run failures, specialist fan-out, and approvals."""

from __future__ import annotations

from typing import Literal

from langgraph.types import Send

from app.orchestration.state import ReviewState


def route_after_step(state: ReviewState) -> Literal["continue", "failed"]:
    """Stop run-level processing after a node records a fatal error."""
    return "failed" if state.get("status") == "failed" else "continue"


def route_specialists(state: ReviewState, specialist_names: list[str]) -> list[Send] | str:
    """Dispatch isolated specialist calls with the same immutable review context."""
    if not specialist_names:
        return "synthesis"
    shared = {
        "run_id": state["run_id"],
        "original_brief": state["original_brief"],
        "client_brief": state.get("client_brief", {}),
        "structured_brief": state["structured_brief"],
        "plan_geometry": state["plan_geometry"],
        "uncertainties": state.get("uncertainties", []),
        "clarification_questions": state.get("clarification_questions", []),
        "specialist_findings": [],
        "agent_disagreements": [],
        "synthesis": {},
        "approval_queue": [],
        "status": "running",
        "errors": [],
        "execution_traces": [],
        "plan_validation": state.get("plan_validation", {}),
        "geometry_tool_calls": [],
    }
    return [Send(f"specialist_{agent_name}", dict(shared)) for agent_name in specialist_names]


def route_after_approval_queue(state: ReviewState) -> Literal["failed", "wait", "end"]:
    """Pause only when one or more supported findings require human decisions."""
    if state.get("status") == "failed":
        return "failed"
    return "wait" if state.get("approval_queue") else "end"

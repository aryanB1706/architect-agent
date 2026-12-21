"""Graph node implementations with trace events and explicit error isolation."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, ClassVar, Protocol

import structlog
from langchain_core.tools import BaseTool
from langgraph.types import interrupt
from pydantic import ValidationError

from app.agents.brief_extractor import BriefAnalystAgent
from app.agents.specialists import (
    AdjacencyReviewAgent,
    CirculationReviewAgent,
    DaylightReviewAgent,
    FurnitureClearanceReviewAgent,
    PrivacyReviewAgent,
)
from app.agents.synthesis import ReviewSynthesisAgent
from app.agents.uncertainty import UncertaintyDetectionAgent
from app.core.errors import ApplicationError
from app.geometry import tools as geometry_tools
from app.geometry.specialist_evidence import PlanInput
from app.observability.tracing import log_agent_event
from app.orchestration.geometry_tools import build_geometry_tools
from app.orchestration.state import ReviewState
from app.schemas.brief import StructuredBrief
from app.schemas.findings import AgentFinding
from app.schemas.geometry import PlanGeometryValidationResult
from app.schemas.plan import ApartmentConstraints, ClientBrief
from app.schemas.review import ApprovalQueueResume
from app.schemas.synthesis import ReviewSynthesis
from app.schemas.uncertainty import Uncertainty, UncertaintyReport

logger = structlog.get_logger(__name__)


class BriefAnalyst(Protocol):
    """Brief extraction interface used by the workflow."""

    async def analyze(self, brief: ClientBrief | str) -> StructuredBrief: ...


class UncertaintyDetector(Protocol):
    """Uncertainty detection interface used by the workflow."""

    async def detect(
        self,
        original_brief: str,
        structured_brief: StructuredBrief,
        apartment_constraints: ApartmentConstraints | None = None,
        plan_data: Mapping[str, Any] | None = None,
    ) -> UncertaintyReport: ...


class SpecialistReviewer(Protocol):
    """One independently callable specialist reviewer."""

    agent_name: ClassVar[str]

    async def review(
        self,
        plan: PlanInput,
        structured_brief: StructuredBrief | Mapping[str, Any] | None = None,
        uncertainties: Sequence[Uncertainty] = (),
    ) -> list[AgentFinding]: ...


class Synthesizer(Protocol):
    """Cross-specialist synthesis interface."""

    async def synthesize(
        self,
        findings: list[AgentFinding],
        uncertainties: list[Uncertainty],
        agent_errors: list[dict[str, Any]],
    ) -> ReviewSynthesis: ...


class GraphDependencies(Protocol):
    """Dependencies injected into graph node factories."""

    brief_analyst: BriefAnalyst
    uncertainty_detector: UncertaintyDetector
    specialists: Mapping[str, SpecialistReviewer]
    synthesizer: Synthesizer
    geometry_tools: Mapping[str, BaseTool]


def default_graph_dependencies() -> GraphDependencies:
    """Construct the production agents and the explicit deterministic tool registry."""
    return _DefaultGraphDependencies(
        brief_analyst=BriefAnalystAgent(),
        uncertainty_detector=UncertaintyDetectionAgent(),
        specialists={
            "circulation": CirculationReviewAgent(),
            "daylight": DaylightReviewAgent(),
            "privacy": PrivacyReviewAgent(),
            "furniture_clearances": FurnitureClearanceReviewAgent(),
            "adjacency": AdjacencyReviewAgent(),
        },
        synthesizer=ReviewSynthesisAgent(),
        geometry_tools={tool.name: tool for tool in build_geometry_tools()},
    )


class _DefaultGraphDependencies:
    def __init__(
        self,
        *,
        brief_analyst: BriefAnalyst,
        uncertainty_detector: UncertaintyDetector,
        specialists: Mapping[str, SpecialistReviewer],
        synthesizer: Synthesizer,
        geometry_tools: Mapping[str, BaseTool],
    ) -> None:
        self.brief_analyst = brief_analyst
        self.uncertainty_detector = uncertainty_detector
        self.specialists = specialists
        self.synthesizer = synthesizer
        self.geometry_tools = geometry_tools


async def run_traced_node(
    node_name: str,
    state: ReviewState,
    operation: Callable[[], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """Execute a run-level node and record a safe success or failure update."""
    started_at = datetime.now(UTC)
    started = time.perf_counter()
    started_trace = _trace(state, node_name, "started", started_at, 0)
    log_agent_event(
        run_id=state.get("run_id"),
        agent_name=node_name,
        step_name=node_name,
        status="started",
    )
    try:
        update = await operation()
    except Exception as exc:
        error_code = exc.code if isinstance(exc, ApplicationError) else "workflow_node_failed"
        latency_ms = int((time.perf_counter() - started) * 1000)
        error = {
            "id": f"{state.get('run_id', 'unknown')}:{node_name}:error",
            "node": node_name,
            "code": error_code,
            "error_type": type(exc).__name__,
        }
        log_agent_event(
            run_id=state.get("run_id"),
            agent_name=node_name,
            step_name=node_name,
            status="failed",
            latency_ms=latency_ms,
            error_code=error_code,
        )
        return {
            "status": "failed",
            "errors": [error],
            "execution_traces": [
                started_trace,
                _trace(
                    state,
                    node_name,
                    "failed",
                    datetime.now(UTC),
                    latency_ms,
                    error_code=error_code,
                ),
            ],
        }

    failed = update.get("status") == "failed"
    latency_ms = int((time.perf_counter() - started) * 1000)
    update.setdefault("status", "running")
    errors = update.get("errors", [])
    trace_error_code = (
        errors[0]["code"] if failed and errors and isinstance(errors[0].get("code"), str) else None
    )
    log_agent_event(
        run_id=state.get("run_id"),
        agent_name=node_name,
        step_name=node_name,
        status="failed" if failed else "completed",
        latency_ms=latency_ms,
        error_code=trace_error_code,
    )
    update["execution_traces"] = [
        started_trace,
        _trace(
            state,
            node_name,
            "failed" if failed else "completed",
            datetime.now(UTC),
            latency_ms,
            error_code=trace_error_code,
        ),
        *update.get("execution_traces", []),
    ]
    return update


def create_workflow_nodes(dependencies: GraphDependencies) -> dict[str, Any]:
    """Create graph node callables around the injected agents and geometry tools."""

    async def brief_analyst_node(state: ReviewState) -> dict[str, Any]:
        async def execute() -> dict[str, Any]:
            client_brief = ClientBrief.model_validate(state.get("client_brief") or {})
            result = await dependencies.brief_analyst.analyze(client_brief)
            return {"structured_brief": result.model_dump(mode="json")}

        return await run_traced_node("brief_analyst", state, execute)

    async def uncertainty_detection_node(state: ReviewState) -> dict[str, Any]:
        async def execute() -> dict[str, Any]:
            structured = StructuredBrief.model_validate(state["structured_brief"])
            plan = state["plan_geometry"]
            constraints = ApartmentConstraints.model_validate(
                {
                    "constraints": plan.get("constraints", []),
                    "adjacency_requirements": plan.get("adjacency_requirements", []),
                }
            )
            report = await dependencies.uncertainty_detector.detect(
                state["original_brief"],
                structured,
                constraints,
                plan,
            )
            return {
                "uncertainties": [item.model_dump(mode="json") for item in report.uncertainties],
                "clarification_questions": report.clarification_questions,
            }

        return await run_traced_node("uncertainty_detection", state, execute)

    async def plan_validation_node(state: ReviewState) -> dict[str, Any]:
        async def execute() -> dict[str, Any]:
            tool = dependencies.geometry_tools.get(geometry_tools.TOOL_VALIDATE_PLAN_GEOMETRY)
            if tool is None:
                raise ApplicationError(
                    "geometry_tool_missing",
                    "The deterministic plan validation tool is not configured",
                    500,
                )
            tool_started = time.perf_counter()
            raw_result = await tool.ainvoke({"plan": state["plan_geometry"]})
            tool_latency_ms = int((time.perf_counter() - tool_started) * 1000)
            result = PlanGeometryValidationResult.model_validate(raw_result)
            call = {
                "id": f"{state['run_id']}:tool:{geometry_tools.TOOL_VALIDATE_PLAN_GEOMETRY}",
                "tool": geometry_tools.TOOL_VALIDATE_PLAN_GEOMETRY,
                "status": "completed",
                "latency_ms": tool_latency_ms,
                "created_at": datetime.now(UTC).isoformat(),
                "plan_hash": result.plan_hash,
            }
            update: dict[str, Any] = {
                "plan_validation": result.model_dump(mode="json"),
                "geometry_tool_calls": [call],
            }
            if not result.valid:
                update["status"] = "failed"
                update["errors"] = [
                    {
                        "id": f"{state['run_id']}:plan_validation:error",
                        "node": "plan_validation",
                        "code": "invalid_plan_geometry",
                        "error_type": "PlanGeometryValidationError",
                        "details": [
                            issue.model_dump(mode="json")
                            for issue in result.issues
                            if issue.severity == "error"
                        ],
                    }
                ]
                call["status"] = "failed"
            log_agent_event(
                run_id=state.get("run_id"),
                agent_name="plan_validation",
                step_name="tool_call",
                tool_name=geometry_tools.TOOL_VALIDATE_PLAN_GEOMETRY,
                status=str(call["status"]),
                latency_ms=tool_latency_ms,
                error_code="invalid_plan_geometry" if not result.valid else None,
            )
            return update

        return await run_traced_node("plan_validation", state, execute)

    async def specialist_analysis_node(state: ReviewState) -> dict[str, Any]:
        async def execute() -> dict[str, Any]:
            return {"status": "running"}

        return await run_traced_node("specialist_analysis", state, execute)

    async def synthesis_node(state: ReviewState) -> dict[str, Any]:
        async def execute() -> dict[str, Any]:
            findings = [
                AgentFinding.model_validate(item) for item in state.get("specialist_findings", [])
            ]
            uncertainties = [
                Uncertainty.model_validate(item) for item in state.get("uncertainties", [])
            ]
            result = await dependencies.synthesizer.synthesize(
                findings,
                uncertainties,
                state.get("errors", []),
            )
            return {
                "synthesis": result.model_dump(mode="json"),
                "agent_disagreements": [
                    item.model_dump(mode="json") for item in result.disagreements
                ],
            }

        return await run_traced_node("synthesis", state, execute)

    async def approval_queue_node(state: ReviewState) -> dict[str, Any]:
        async def execute() -> dict[str, Any]:
            escalated_finding_ids = {
                str(finding_id)
                for disagreement in state.get("agent_disagreements", [])
                if disagreement.get("escalated")
                or disagreement.get("resolution_status") == "unresolved"
                for finding_id in disagreement.get("finding_ids", [])
            }
            queue: list[dict[str, Any]] = []
            for raw_finding in state.get("specialist_findings", []):
                finding = AgentFinding.model_validate(raw_finding)
                if finding.grounding_status != "supported":
                    continue
                if (
                    finding.severity in {"critical", "high"}
                    or finding.requires_human_approval
                    or finding.id in escalated_finding_ids
                ):
                    queue.append(
                        {
                            "finding_id": finding.id,
                            "decision": "pending",
                            "finding": finding.model_dump(mode="json"),
                        }
                    )
            return {
                "approval_queue": queue,
                "status": "awaiting_approval" if queue else "completed",
                "execution_traces": (
                    [_trace(state, "await_human_approval", "started", datetime.now(UTC), 0)]
                    if queue
                    else []
                ),
            }

        return await run_traced_node("human_approval_queue", state, execute)

    async def await_human_approval_node(state: ReviewState) -> dict[str, Any]:
        pending = [
            item for item in state.get("approval_queue", []) if item.get("decision") == "pending"
        ]
        try:
            resumed = ApprovalQueueResume.model_validate(
                interrupt(
                    {
                        "run_id": state["run_id"],
                        "pending_approvals": pending,
                        "clarification_questions": state.get("clarification_questions", []),
                    }
                )
            )
        except ValidationError as exc:
            return _approval_resume_error(state, "invalid_approval_response", exc)

        decisions = {item.finding_id: item.decision for item in resumed.decisions}
        pending_ids = {str(item["finding_id"]) for item in pending}
        if set(decisions) != pending_ids:
            return _approval_resume_error(
                state,
                "incomplete_approval_response",
                ValueError("Every pending finding must have exactly one decision"),
            )
        updated_queue = [
            {**item, "decision": decisions[str(item["finding_id"])]}
            for item in state.get("approval_queue", [])
        ]
        now = datetime.now(UTC)
        approval_started = next(
            (
                item
                for item in state.get("execution_traces", [])
                if item.get("node") == "await_human_approval" and item.get("status") == "started"
            ),
            None,
        )
        started_at = (
            datetime.fromisoformat(approval_started["created_at"])
            if approval_started is not None
            else now
        )
        return {
            "approval_queue": updated_queue,
            "status": "completed",
            "execution_traces": [
                _trace(
                    state,
                    "await_human_approval",
                    "completed",
                    now,
                    int((now - started_at).total_seconds() * 1000),
                ),
            ],
        }

    async def specialist_node(state: ReviewState, agent_name: str) -> dict[str, Any]:
        node_name = f"specialist_{agent_name}"
        started_at = datetime.now(UTC)
        started = time.perf_counter()
        started_trace = _trace(state, node_name, "started", started_at, 0)
        log_agent_event(
            run_id=state.get("run_id"),
            agent_name=agent_name,
            step_name=node_name,
            status="started",
        )
        agent = dependencies.specialists[agent_name]
        try:
            structured = StructuredBrief.model_validate(state["structured_brief"])
            uncertainties = [
                Uncertainty.model_validate(item) for item in state.get("uncertainties", [])
            ]
            findings = await agent.review(
                state["plan_geometry"],
                structured_brief=structured,
                uncertainties=uncertainties,
            )
        except Exception as exc:
            error_code = exc.code if isinstance(exc, ApplicationError) else "specialist_failed"
            latency_ms = int((time.perf_counter() - started) * 1000)
            error = {
                "id": f"{state.get('run_id', 'unknown')}:{node_name}:error",
                "node": node_name,
                "agent": agent_name,
                "code": error_code,
                "error_type": type(exc).__name__,
            }
            log_agent_event(
                run_id=state.get("run_id"),
                agent_name=agent_name,
                step_name=node_name,
                status="failed",
                latency_ms=latency_ms,
                error_code=error_code,
            )
            return {
                "errors": [error],
                "execution_traces": [
                    started_trace,
                    _trace(
                        state,
                        node_name,
                        "failed",
                        datetime.now(UTC),
                        latency_ms,
                        error_code=error_code,
                    ),
                ],
            }
        latency_ms = int((time.perf_counter() - started) * 1000)
        log_agent_event(
            run_id=state.get("run_id"),
            agent_name=agent_name,
            step_name=node_name,
            status="completed",
            latency_ms=latency_ms,
        )
        return {
            "specialist_findings": [item.model_dump(mode="json") for item in findings],
            "execution_traces": [
                started_trace,
                _trace(
                    state,
                    node_name,
                    "completed",
                    datetime.now(UTC),
                    latency_ms,
                ),
            ],
        }

    nodes: dict[str, Any] = {
        "brief_analyst": brief_analyst_node,
        "uncertainty_detection": uncertainty_detection_node,
        "plan_validation": plan_validation_node,
        "specialist_analysis": specialist_analysis_node,
        "synthesis": synthesis_node,
        "human_approval_queue": approval_queue_node,
        "await_human_approval": await_human_approval_node,
    }
    for name in dependencies.specialists:

        async def run_specialist(
            state: ReviewState,
            current_agent: str = name,
        ) -> dict[str, Any]:
            return await specialist_node(state, current_agent)

        nodes[f"specialist_{name}"] = run_specialist
    return nodes


def _approval_resume_error(
    state: ReviewState,
    code: str,
    error: Exception,
) -> dict[str, Any]:
    """Return an explicit, redacted failure when resumed approval data is invalid."""
    logger.warning(
        "approval_resume_invalid",
        run_id=state.get("run_id"),
        error_code=code,
        error_type=type(error).__name__,
    )
    now = datetime.now(UTC)
    return {
        "status": "failed",
        "errors": [
            {
                "id": f"{state.get('run_id', 'unknown')}:await_human_approval:error",
                "node": "await_human_approval",
                "code": code,
                "error_type": type(error).__name__,
            }
        ],
        "execution_traces": [
            _trace(state, "await_human_approval", "failed", now, 0, error_code=code)
        ],
    }


def _trace(
    state: ReviewState,
    node_name: str,
    status: str,
    started_at: datetime,
    latency_ms: int,
    *,
    error_code: str | None = None,
) -> dict[str, Any]:
    """Build a JSON-safe trace event with no prompts, payloads, or exception text."""
    event: dict[str, Any] = {
        "event_id": f"{state.get('run_id', 'unknown')}:{node_name}:{status}",
        "run_id": state.get("run_id"),
        "node": node_name,
        "status": status,
        "created_at": started_at.isoformat(),
        "latency_ms": max(0, latency_ms),
    }
    if error_code is not None:
        event["error_code"] = error_code
    return event

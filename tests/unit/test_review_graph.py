"""Mocked-agent tests for the checkpointable multi-agent review graph."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.geometry import tools as geometry_tools
from app.orchestration.geometry_tools import build_geometry_tools
from app.orchestration.graph import build_review_graph, resume_review, run_review
from app.orchestration.state import create_initial_review_state, review_config
from app.schemas.brief import StructuredBrief
from app.schemas.findings import AgentFinding, Recommendation
from app.schemas.plan import ClientBrief
from app.schemas.synthesis import AgentDisagreement, ReviewSynthesis
from app.schemas.uncertainty import UncertaintyReport

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "sample_plan.json"
SPECIALISTS: dict[str, str] = {
    "circulation": "circulation",
    "daylight": "daylight",
    "privacy": "privacy",
    "furniture_clearances": "furniture_clearances",
    "adjacency": "adjacency",
}


class FakeBriefAnalyst:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[str] = []

    async def analyze(self, brief: ClientBrief | str) -> StructuredBrief:
        if self.error is not None:
            raise self.error
        text = brief.text if isinstance(brief, ClientBrief) else brief
        self.calls.append(text)
        return StructuredBrief(original_brief=text)


class FakeUncertaintyDetector:
    def __init__(self) -> None:
        self.calls = 0

    async def detect(self, *args: Any, **kwargs: Any) -> UncertaintyReport:
        self.calls += 1
        return UncertaintyReport()


class FakeSpecialist:
    def __init__(
        self,
        name: str,
        finding: AgentFinding | None = None,
        *,
        error: Exception | None = None,
        delay: float = 0.02,
        active: list[int] | None = None,
    ) -> None:
        self.agent_name = name
        self.finding = finding
        self.error = error
        self.delay = delay
        self.active = active
        self.calls = 0

    async def review(self, plan, structured_brief=None, uncertainties=()):
        self.calls += 1
        if self.active is not None:
            self.active[0] += 1
            self.active[1] = max(self.active[1], self.active[0])
        try:
            await asyncio.sleep(self.delay)
            if self.error is not None:
                raise self.error
            return [self.finding] if self.finding is not None else []
        finally:
            if self.active is not None:
                self.active[0] -= 1


class FakeSynthesizer:
    def __init__(
        self,
        *,
        error: Exception | None = None,
        disagreements: list[AgentDisagreement] | None = None,
    ) -> None:
        self.error = error
        self.disagreements = list(disagreements or [])
        self.received_errors: list[dict[str, Any]] = []
        self.calls = 0

    async def synthesize(self, findings, uncertainties, agent_errors) -> ReviewSynthesis:
        self.calls += 1
        self.received_errors = list(agent_errors)
        if self.error is not None:
            raise self.error
        supported = [item for item in findings if item.grounding_status == "supported"]
        return ReviewSynthesis(
            summary=f"Synthesized {len(supported)} supported specialist finding(s).",
            key_finding_ids=[item.id for item in supported],
            disagreements=self.disagreements,
        )


@dataclass
class FakeDependencies:
    brief_analyst: FakeBriefAnalyst
    uncertainty_detector: FakeUncertaintyDetector
    specialists: dict[str, FakeSpecialist]
    synthesizer: FakeSynthesizer
    geometry_tools: dict[str, Any]


def read_plan() -> dict[str, Any]:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def make_finding(
    agent: str,
    category: str,
    *,
    severity: str = "medium",
    evidence_ids: list[str] | None = None,
) -> AgentFinding:
    citations = evidence_ids or [f"EV-{category}-001"]
    return AgentFinding(
        id=f"FND-{agent}-001",
        agent=agent,
        category=category,
        severity=severity,
        title=f"{agent} finding",
        claim=f"{agent} found a condition to review.",
        evidence_ids=citations,
        recommendation=Recommendation(
            title=f"Review {agent}",
            description="Review the evidence and confirm the intended design.",
            evidence_ids=citations,
        ),
        confidence=0.8,
        requires_human_approval=severity in {"critical", "high"},
        finding_type="potential_risk",
        grounding_status="supported",
    )


def make_dependencies(
    *,
    findings: dict[str, AgentFinding | None] | None = None,
    failed_agents: set[str] | None = None,
    active: list[int] | None = None,
    brief_error: Exception | None = None,
    synthesis_error: Exception | None = None,
    disagreements: list[AgentDisagreement] | None = None,
) -> FakeDependencies:
    finding_map = findings or {}
    failed = failed_agents or set()
    return FakeDependencies(
        brief_analyst=FakeBriefAnalyst(error=brief_error),
        uncertainty_detector=FakeUncertaintyDetector(),
        specialists={
            name: FakeSpecialist(
                name,
                finding_map.get(name),
                error=RuntimeError("redacted specialist failure") if name in failed else None,
                active=active,
            )
            for name in SPECIALISTS
        },
        synthesizer=FakeSynthesizer(error=synthesis_error, disagreements=disagreements),
        geometry_tools={
            tool.name: tool
            for tool in build_geometry_tools()
            if tool.name == geometry_tools.TOOL_VALIDATE_PLAN_GEOMETRY
        },
    )


@pytest.mark.asyncio
async def test_graph_runs_independent_specialists_in_parallel_and_synthesizes() -> None:
    active = [0, 0]
    findings = {name: make_finding(name, category) for name, category in SPECIALISTS.items()}
    dependencies = make_dependencies(findings=findings, active=active)
    run_id = uuid4()
    graph = build_review_graph(
        dependencies=dependencies,
        checkpointer=InMemorySaver(),
    )

    result = await run_review(graph, create_initial_review_state(run_id, read_plan()))

    assert result["status"] == "completed"
    assert active[1] > 1
    assert all(agent.calls == 1 for agent in dependencies.specialists.values())
    assert dependencies.uncertainty_detector.calls == 1
    assert dependencies.synthesizer.calls == 1
    assert len(result["specialist_findings"]) == len(SPECIALISTS)
    assert result["synthesis"]["key_finding_ids"]
    assert result["agent_disagreements"] == []
    assert result["plan_validation"]["valid"] is True
    assert result["geometry_tool_calls"][0]["tool"] == geometry_tools.TOOL_VALIDATE_PLAN_GEOMETRY
    node_names = {item["node"] for item in result["execution_traces"]}
    assert {
        "brief_analyst",
        "uncertainty_detection",
        "plan_validation",
        "specialist_analysis",
        "specialist_circulation",
        "specialist_daylight",
        "specialist_privacy",
        "specialist_furniture_clearances",
        "specialist_adjacency",
        "synthesis",
        "human_approval_queue",
    } <= node_names
    assert all(
        "prompt" not in trace and "messages" not in trace for trace in result["execution_traces"]
    )


@pytest.mark.asyncio
async def test_high_severity_findings_pause_until_human_decisions_resume_graph() -> None:
    finding = make_finding("daylight", "daylight", severity="high")
    dependencies = make_dependencies(findings={"daylight": finding})
    run_id = uuid4()
    checkpointer = InMemorySaver()
    graph = build_review_graph(dependencies=dependencies, checkpointer=checkpointer)
    config = review_config(run_id)

    paused = await graph.ainvoke(create_initial_review_state(run_id, read_plan()), config=config)

    assert paused["status"] == "awaiting_approval"
    assert paused["approval_queue"][0]["finding_id"] == finding.id
    assert paused.get("__interrupt__")
    assert paused["approval_queue"][0]["decision"] == "pending"

    completed = await resume_review(
        graph,
        run_id,
        {"decisions": [{"finding_id": finding.id, "decision": "accepted"}]},
    )

    assert completed["status"] == "completed"
    assert completed["approval_queue"][0]["decision"] == "accepted"
    assert any(
        trace["node"] == "await_human_approval" and trace["status"] == "completed"
        for trace in completed["execution_traces"]
    )
    event_ids = [trace["event_id"] for trace in completed["execution_traces"]]
    queue_started = event_ids.index(f"{run_id}:human_approval_queue:started")
    queue_completed = event_ids.index(f"{run_id}:human_approval_queue:completed")
    await_started = event_ids.index(f"{run_id}:await_human_approval:started")
    await_completed = event_ids.index(f"{run_id}:await_human_approval:completed")
    assert queue_started < queue_completed < await_started < await_completed


@pytest.mark.asyncio
async def test_specialist_completed_trace_timestamp_is_not_before_started() -> None:
    dependencies = make_dependencies(
        findings={"circulation": make_finding("circulation", "circulation")}
    )
    run_id = uuid4()
    graph = build_review_graph(dependencies=dependencies, checkpointer=InMemorySaver())

    result = await run_review(graph, create_initial_review_state(run_id, read_plan()))

    by_id = {trace["event_id"]: trace for trace in result["execution_traces"]}
    started = by_id[f"{run_id}:specialist_circulation:started"]["created_at"]
    completed = by_id[f"{run_id}:specialist_circulation:completed"]["created_at"]
    assert completed > started


@pytest.mark.asyncio
async def test_graph_propagates_synthesis_disagreements_to_shared_state() -> None:
    privacy_finding = make_finding("privacy", "privacy", evidence_ids=["EV-privacy-001"])
    daylight_finding = make_finding("daylight", "daylight", evidence_ids=["EV-daylight-001"])
    disagreement = AgentDisagreement(
        id="DIS-0001",
        description="Privacy recommends screening while daylight recommends open glazing.",
        finding_ids=[privacy_finding.id, daylight_finding.id],
        evidence_ids=["EV-privacy-001", "EV-daylight-001"],
        tradeoff="Privacy versus natural light.",
        alternatives=["Add translucent screening", "Keep clear glazing"],
        resolution_status="tradeoff_identified",
        resolution_summary="Client decision required.",
    )
    dependencies = make_dependencies(
        findings={"privacy": privacy_finding, "daylight": daylight_finding},
        disagreements=[disagreement],
    )
    graph = build_review_graph(dependencies=dependencies, checkpointer=InMemorySaver())

    result = await run_review(graph, create_initial_review_state(uuid4(), read_plan()))

    assert result["status"] == "completed"
    assert len(result["agent_disagreements"]) == 1
    assert result["agent_disagreements"][0]["id"] == "DIS-0001"
    assert result["synthesis"]["disagreements"][0]["id"] == "DIS-0001"


@pytest.mark.asyncio
async def test_unresolved_medium_conflict_escalates_both_findings_for_human_approval() -> None:
    privacy_finding = make_finding("privacy", "privacy", severity="medium")
    daylight_finding = make_finding("daylight", "daylight", severity="medium")
    disagreement = AgentDisagreement(
        id="DIS-ESC-1",
        description="Unresolved conflict between privacy and daylight.",
        finding_ids=[privacy_finding.id, daylight_finding.id],
        evidence_ids=["EV-privacy-001", "EV-daylight-001"],
        tradeoff="Privacy versus natural light.",
        alternatives=["Add louvers", "Keep clear glazing"],
        resolution_status="unresolved",
        resolution_summary="Client decision required.",
    )
    dependencies = make_dependencies(
        findings={"privacy": privacy_finding, "daylight": daylight_finding},
        disagreements=[disagreement],
    )
    run_id = uuid4()
    graph = build_review_graph(dependencies=dependencies, checkpointer=InMemorySaver())

    paused = await graph.ainvoke(
        create_initial_review_state(run_id, read_plan()),
        config=review_config(run_id),
    )

    assert paused["status"] == "awaiting_approval"
    assert {item["finding_id"] for item in paused["approval_queue"]} == {
        privacy_finding.id,
        daylight_finding.id,
    }


@pytest.mark.asyncio
async def test_invalid_approval_resume_payload_fails_cleanly() -> None:
    finding = make_finding("daylight", "daylight", severity="high")
    dependencies = make_dependencies(findings={"daylight": finding})
    run_id = uuid4()
    graph = build_review_graph(dependencies=dependencies, checkpointer=InMemorySaver())

    paused = await graph.ainvoke(
        create_initial_review_state(run_id, read_plan()),
        config=review_config(run_id),
    )
    assert paused["status"] == "awaiting_approval"

    failed = await resume_review(graph, run_id, {"decisions": [{"finding_id": finding.id}]})

    assert failed["status"] == "failed"
    assert failed["errors"][0]["code"] == "invalid_approval_response"
    assert any(
        trace["node"] == "await_human_approval"
        and trace["status"] == "failed"
        and trace["error_code"] == "invalid_approval_response"
        for trace in failed["execution_traces"]
    )


@pytest.mark.asyncio
async def test_incomplete_approval_resume_payload_fails_cleanly() -> None:
    first = make_finding("daylight", "daylight", severity="high")
    second = make_finding("privacy", "privacy", severity="critical")
    dependencies = make_dependencies(findings={"daylight": first, "privacy": second})
    run_id = uuid4()
    graph = build_review_graph(dependencies=dependencies, checkpointer=InMemorySaver())

    paused = await graph.ainvoke(
        create_initial_review_state(run_id, read_plan()),
        config=review_config(run_id),
    )
    assert paused["status"] == "awaiting_approval"

    failed = await resume_review(
        graph,
        run_id,
        {"decisions": [{"finding_id": first.id, "decision": "accepted"}]},
    )

    assert failed["status"] == "failed"
    assert failed["errors"][0]["code"] == "incomplete_approval_response"
    assert any(
        trace["node"] == "await_human_approval"
        and trace["status"] == "failed"
        and trace["error_code"] == "incomplete_approval_response"
        for trace in failed["execution_traces"]
    )


@pytest.mark.asyncio
async def test_specialist_failure_is_isolated_and_reaches_synthesis() -> None:
    dependencies = make_dependencies(failed_agents={"daylight"})
    run_id = uuid4()
    graph = build_review_graph(dependencies=dependencies, checkpointer=InMemorySaver())

    result = await run_review(graph, create_initial_review_state(run_id, read_plan()))

    assert result["status"] == "completed"
    assert any(item["agent"] == "daylight" for item in result["errors"])
    assert dependencies.synthesizer.received_errors
    assert any(
        item["node"] == "specialist_daylight" and item["status"] == "failed"
        for item in result["execution_traces"]
    )
    assert all(
        dependencies.specialists[name].calls == 1 for name in SPECIALISTS if name != "daylight"
    )


@pytest.mark.asyncio
async def test_invalid_geometry_routes_to_failure_without_specialist_calls() -> None:
    plan = read_plan()
    plan["levels"][0]["rooms"][0]["polygon"] = plan["levels"][0]["rooms"][1]["polygon"]
    dependencies = make_dependencies()
    graph = build_review_graph(dependencies=dependencies, checkpointer=InMemorySaver())

    result = await run_review(graph, create_initial_review_state(uuid4(), plan))

    assert result["status"] == "failed"
    assert result["errors"][0]["code"] == "invalid_plan_geometry"
    assert result["plan_validation"]["valid"] is False
    assert any(
        item["node"] == "plan_validation" and item["status"] == "failed"
        for item in result["execution_traces"]
    )
    assert all(agent.calls == 0 for agent in dependencies.specialists.values())
    assert dependencies.synthesizer.calls == 0


@pytest.mark.asyncio
async def test_brief_failure_is_explicit_and_stops_downstream_nodes() -> None:
    dependencies = make_dependencies(brief_error=RuntimeError("sensitive model response"))
    graph = build_review_graph(dependencies=dependencies, checkpointer=InMemorySaver())

    result = await run_review(graph, create_initial_review_state(uuid4(), read_plan()))

    assert result["status"] == "failed"
    assert result["errors"][0]["code"] == "workflow_node_failed"
    assert "sensitive model response" not in str(result["errors"])
    assert dependencies.uncertainty_detector.calls == 0
    assert all(agent.calls == 0 for agent in dependencies.specialists.values())


@pytest.mark.asyncio
async def test_synthesis_failure_marks_run_failed_without_approval() -> None:
    dependencies = make_dependencies(synthesis_error=RuntimeError("synthesis failed"))
    graph = build_review_graph(dependencies=dependencies, checkpointer=InMemorySaver())

    result = await run_review(graph, create_initial_review_state(uuid4(), read_plan()))

    assert result["status"] == "failed"
    assert dependencies.synthesizer.calls == 1
    assert not any(item["node"] == "human_approval_queue" for item in result["execution_traces"])
    assert any(
        item["node"] == "synthesis" and item["status"] == "failed"
        for item in result["execution_traces"]
    )


@pytest.mark.asyncio
async def test_run_id_is_the_checkpoint_thread_id() -> None:
    run_id = uuid4()
    assert review_config(run_id) == {"configurable": {"thread_id": str(run_id)}}


def test_synthesis_keeps_disagreements_as_first_class_schema_records() -> None:
    disagreement = AgentDisagreement(
        id="DIS-1",
        description="Two agents identify a tradeoff.",
        finding_ids=["FND-1", "FND-2"],
        evidence_ids=["EV-1"],
        tradeoff="Privacy versus openness.",
        alternatives=["Keep the rooms separate", "Use a screened connection"],
        resolution_status="unresolved",
        resolution_summary="The client must choose the priority.",
    )
    synthesis = ReviewSynthesis(
        summary="There is an unresolved tradeoff.",
        disagreements=[disagreement],
    )

    assert synthesis.disagreements[0].tradeoff == "Privacy versus openness."

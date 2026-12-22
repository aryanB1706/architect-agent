"""Reproducible demonstration of the Rkitect AI workflow on a compact two-bedroom brief.

Run from the repository root with ``python -m scripts.demo_workflow``.

The deterministic stages (geometry tools, evidence collectors, uncertainty detection)
run for real. The LLM-backed agents are replaced by contract-level stubs so the demo is
fully offline and deterministic; no Groq API call is made.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import structlog
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from app.agents.uncertainty import UncertaintyDetectionAgent
from app.geometry import tools as geometry_tools
from app.geometry.specialist_evidence import (
    collect_adjacency_evidence,
    collect_daylight_evidence,
    collect_privacy_evidence,
)
from app.orchestration.geometry_tools import build_geometry_tools
from app.orchestration.graph import build_review_graph, resume_review, run_review
from app.orchestration.state import create_initial_review_state, review_config
from app.schemas.brief import (
    FurnitureRequirement,
    RoomRequirement,
    StructuredBrief,
)
from app.schemas.findings import AgentFinding, Recommendation
from app.schemas.plan import ApartmentPlan
from app.schemas.synthesis import ReviewSynthesis
from app.schemas.uncertainty import UncertaintyReport

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = ROOT / "tests" / "fixtures" / "demo_compact_two_bedroom.json"


def load_demo_plan() -> ApartmentPlan:
    """Load and validate the original demonstration plan fixture."""
    return ApartmentPlan.model_validate(json.loads(FIXTURE_PATH.read_text(encoding="utf-8")))


def build_structured_brief(plan: ApartmentPlan) -> StructuredBrief:
    """Represent the brief analyst output without calling an LLM."""
    return StructuredBrief(
        original_brief=plan.brief.text,
        required_rooms=[
            RoomRequirement(name="Living room", purpose="living"),
            RoomRequirement(name="Kitchen", purpose="cooking"),
            RoomRequirement(name="Primary bedroom", purpose="sleeping"),
            RoomRequirement(name="Bedroom 2 / Study", purpose="bedroom or study"),
        ],
        client_preferences=[
            "open living room",
            "kitchen visually connected but not fully exposed",
            "private primary bedroom",
            "maximise storage",
            "wide circulation",
        ],
        functional_requirements=["work from home", "host parents occasionally"],
        apartment_constraints=["approximately 92 sq m"],
        furniture_requirements=[
            FurnitureRequirement(
                item="eight-seat dining table",
                room="living room",
                requirements=["8 seats"],
            )
        ],
        assumptions=[
            "Neighbouring buildings do not overlook the apartment; no survey data was supplied."
        ],
        unknowns=[
            "north direction",
            "drawing scale",
            "window sill heights",
            "neighbouring buildings",
        ],
    )


@dataclass(frozen=True)
class DeterministicResults:
    """Measurements and evidence that can be established without an LLM."""

    total_area_m2: float
    geometry_valid: bool
    geometry_warnings: list[str]
    privacy_door_evidence_id: str
    privacy_boundary_evidence_id: str
    a2_status: str
    a2_evidence_id: str
    daylight_ratio_statuses: list[str]


def run_deterministic_analysis(plan: ApartmentPlan) -> DeterministicResults:
    """Run the real geometry tools and evidence collectors on the demo plan."""
    validation = geometry_tools.validate_plan_geometry(plan)
    total_area_mm2 = 0.0
    for level in plan.levels:
        for room in level.rooms:
            area = geometry_tools.calculate_room_area(plan, room.id)
            if area.area is not None:
                total_area_mm2 += area.area.value
    total_area = total_area_mm2 / 1_000_000

    privacy = collect_privacy_evidence(plan)
    door = next(
        item
        for item in privacy.evidence
        if item.metric == "direct_door_connection"
        and {"room-living", "room-primary"} <= set(item.subject_ids)
    )
    boundary = next(
        item
        for item in privacy.evidence
        if item.metric == "shared_boundary_length"
        and {"room-living", "room-primary"} <= set(item.subject_ids)
    )
    adjacency = collect_adjacency_evidence(plan)
    a2 = next(
        item
        for item in adjacency.evidence
        if item.metric == "adjacency_requirement_status" and "A2" in item.subject_ids
    )
    daylight = collect_daylight_evidence(plan)
    ratio_statuses = sorted(
        {
            str(item.value)
            for item in daylight.evidence
            if item.metric == "window_to_floor_area_ratio_status"
        }
    )
    return DeterministicResults(
        total_area_m2=total_area,
        geometry_valid=validation.valid,
        geometry_warnings=[
            issue.message for issue in validation.issues if issue.severity == "warning"
        ],
        privacy_door_evidence_id=door.id,
        privacy_boundary_evidence_id=boundary.id,
        a2_status=str(a2.value),
        a2_evidence_id=a2.id,
        daylight_ratio_statuses=ratio_statuses,
    )


async def run_uncertainty_detection(
    plan: ApartmentPlan,
    structured: StructuredBrief,
) -> UncertaintyReport:
    """Run the real deterministic uncertainty detector (semantic LLM pass disabled)."""
    agent = UncertaintyDetectionAgent(enable_semantic_analysis=False)
    return await agent.detect(
        plan.brief.text,
        structured,
        plan.apartment_constraints,
        plan.model_dump(mode="json"),
    )


def privacy_finding(results: DeterministicResults) -> AgentFinding:
    """A grounded high-severity finding that must be held for human approval."""
    evidence_ids = [
        results.privacy_boundary_evidence_id,
        results.privacy_door_evidence_id,
    ]
    return AgentFinding(
        id="FND-privacy-demo-001",
        agent="privacy",
        category="privacy",
        severity="high",
        title="Primary bedroom is entered directly from the living room",
        claim=(
            "The living room and primary bedroom share a 4800 mm boundary and are joined "
            "by door 'door-living-primary'. Adjacency requirement A2 prohibits direct "
            "access, and the brief asks the primary bedroom to feel private."
        ),
        evidence_ids=evidence_ids,
        recommendation=Recommendation(
            title="Relocate the primary bedroom entrance",
            description=(
                "Move the primary bedroom door to the hall or add a vestibule so the room "
                "cannot be entered directly from the living room."
            ),
            evidence_ids=evidence_ids,
        ),
        confidence=0.9,
        requires_human_approval=True,
        finding_type="verified",
        grounding_status="supported",
    )


def unverified_daylight_finding() -> AgentFinding:
    """A claim that cannot be grounded because window height data is missing."""
    evidence_ids = ["EV-DAYLIGHT-UNVERIFIED-0001"]
    return AgentFinding(
        id="FND-daylight-demo-001",
        agent="daylight",
        category="daylight",
        severity="high",
        title="Living room daylight ratio may be below target",
        claim="The living room window-to-floor ratio may be below the 0.125 target.",
        evidence_ids=evidence_ids,
        recommendation=Recommendation(
            title="Confirm window dimensions before judging daylight",
            description="Provide window height and sill height so the ratio can be measured.",
            evidence_ids=evidence_ids,
        ),
        confidence=0.4,
        requires_human_approval=True,
        finding_type="potential_risk",
        grounding_status="unsupported",
        assumptions=[
            "Assumption: Window height and sill height were not supplied; the ratio was "
            "not measured."
        ],
    )


class StaticBriefAnalyst:
    """Brief analyst stub returning a prepared structured brief."""

    def __init__(self, structured: StructuredBrief) -> None:
        self._structured = structured

    async def analyze(self, brief: Any) -> StructuredBrief:
        return self._structured


class StaticSpecialist:
    """Specialist stub returning fixed findings or a fixed failure."""

    def __init__(
        self,
        agent_name: str,
        findings: list[AgentFinding] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.agent_name = agent_name
        self._findings = findings or []
        self._error = error

    async def review(
        self,
        plan: Any,
        structured_brief: Any = None,
        uncertainties: Any = (),
    ) -> list[AgentFinding]:
        if self._error is not None:
            raise self._error
        return list(self._findings)


class StaticSynthesizer:
    """Synthesis stub that keeps only grounded findings as key results."""

    async def synthesize(
        self,
        findings: list[AgentFinding],
        uncertainties: list[Any],
        agent_errors: list[dict[str, Any]],
    ) -> ReviewSynthesis:
        supported = [item for item in findings if item.grounding_status == "supported"]
        return ReviewSynthesis(
            summary=(
                f"{len(supported)} grounded finding(s); "
                f"{len(agent_errors)} agent failure(s) recorded."
            ),
            key_finding_ids=[item.id for item in supported],
        )


@dataclass
class DemoDependencies:
    """Dependency bundle accepted by the workflow graph."""

    brief_analyst: StaticBriefAnalyst
    uncertainty_detector: UncertaintyDetectionAgent
    specialists: dict[str, StaticSpecialist]
    synthesizer: StaticSynthesizer
    geometry_tools: dict[str, Any]


def build_dependencies(
    structured: StructuredBrief,
    *,
    privacy: list[AgentFinding] | None = None,
    daylight: list[AgentFinding] | None = None,
    daylight_error: Exception | None = None,
) -> DemoDependencies:
    """Assemble deterministic-real and stub agents for a demo run."""
    specialists = {
        name: StaticSpecialist(name)
        for name in ("circulation", "privacy", "daylight", "furniture_clearances", "adjacency")
    }
    specialists["privacy"] = StaticSpecialist("privacy", privacy)
    specialists["daylight"] = StaticSpecialist("daylight", daylight, error=daylight_error)
    return DemoDependencies(
        brief_analyst=StaticBriefAnalyst(structured),
        uncertainty_detector=UncertaintyDetectionAgent(enable_semantic_analysis=False),
        specialists=specialists,
        synthesizer=StaticSynthesizer(),
        geometry_tools={
            tool.name: tool
            for tool in build_geometry_tools()
            if tool.name == geometry_tools.TOOL_VALIDATE_PLAN_GEOMETRY
        },
    )


async def run_approval_demo(
    plan: ApartmentPlan,
    structured: StructuredBrief,
    results: DeterministicResults,
) -> None:
    """Run the graph until the approval interrupt, then resume with acceptance."""
    print("\n== 4. Workflow run: approval queue and resume ==")
    dependencies = build_dependencies(
        structured,
        privacy=[privacy_finding(results)],
        daylight=[unverified_daylight_finding()],
    )
    run_id = uuid4()
    graph = build_review_graph(dependencies=dependencies, checkpointer=InMemorySaver())

    paused = await graph.ainvoke(
        create_initial_review_state(run_id, plan),
        config=review_config(run_id),
    )
    queue_ids = [item["finding_id"] for item in paused["approval_queue"]]
    print(f"status after workflow: {paused['status']}")
    print(f"approval queue: {queue_ids}")
    print(
        f"unsupported daylight finding queued for approval: {'FND-daylight-demo-001' in queue_ids}"
    )

    decisions = {
        "decisions": [
            {"finding_id": item["finding_id"], "decision": "accepted"}
            for item in paused["approval_queue"]
        ]
    }
    completed = await resume_review(graph, run_id, decisions)
    print(f"status after human decision: {completed['status']}")
    print(
        "recorded decisions: "
        f"{[(item['finding_id'], item['decision']) for item in completed['approval_queue']]}"
    )


async def run_specialist_failure_demo(
    plan: ApartmentPlan,
    structured: StructuredBrief,
    results: DeterministicResults,
) -> None:
    """Show a specialist failure being tracked while other findings survive."""
    print("\n== 5. Second run: specialist failure ==")
    medium = privacy_finding(results).model_copy(
        update={
            "id": "FND-privacy-demo-002",
            "severity": "medium",
            "requires_human_approval": False,
        }
    )
    dependencies = build_dependencies(
        structured,
        privacy=[medium],
        daylight_error=RuntimeError("simulated Groq timeout"),
    )
    graph = build_review_graph(dependencies=dependencies, checkpointer=InMemorySaver())

    result = await run_review(graph, create_initial_review_state(uuid4(), plan))

    print(f"status: {result['status']}")
    print(f"errors: {[(item['node'], item['code']) for item in result['errors']]}")
    print(f"preserved findings: {[item['id'] for item in result['specialist_findings']]}")
    failed_steps = [
        (item["node"], item["status"])
        for item in result["execution_traces"]
        if item["status"] == "failed"
    ]
    print(f"failed trace steps: {failed_steps}")


def run_plan_failure_demo() -> None:
    """Show unreadable plan bytes and a missing room field being rejected."""
    print("\n== 6. Plan input failures ==")
    try:
        ApartmentPlan.model_validate_json(b"\xff\xfe\x00")
    except ValidationError as exc:
        print(
            "unreadable plan: rejected with "
            f"{len(exc.errors())} validation error(s) "
            f"({exc.errors()[0]['type']})"
        )

    data = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    data["levels"][0]["rooms"][0].pop("polygon")
    try:
        ApartmentPlan.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        print(f"missing room dimensions: rejected at {first['loc']} ({first['type']})")


def run_unsupported_claim_demo() -> None:
    """Show an unsupported claim cannot be marked as verified."""
    print("\n== 7. Unsupported claim handling ==")
    payload = {
        **unverified_daylight_finding().model_dump(),
        "finding_type": "verified",
    }
    try:
        AgentFinding.model_validate(payload)
    except ValidationError as exc:
        print(f"schema block: {exc.errors()[0]['msg']}")
    print(
        "workflow block: unsupported findings are excluded from the approval queue (see section 4)."
    )


async def main() -> None:
    """Run every demonstration section."""
    # Keep the narrative readable: workflow step logs are summarized by the sections below,
    # including the simulated specialist failure whose trace is printed explicitly.
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.CRITICAL))
    plan = load_demo_plan()
    structured = build_structured_brief(plan)
    results = run_deterministic_analysis(plan)

    print("== 1. Input ==")
    print(f"project: {plan.project.id} ({plan.project.units})")
    print(f"rooms: {len(plan.levels[0].rooms)}")
    print(f"measured total room area: {results.total_area_m2:.2f} m2 (brief: ~92 sq m)")

    print("\n== 2. Safe conclusions vs unverifiable items ==")
    print(f"geometry valid: {results.geometry_valid}")
    print(f"A2 primary/living direct-access requirement: {results.a2_status}")
    print(
        "safe: room areas, shared boundaries, door connections, and the A2 violation "
        "are measured from the supplied geometry."
    )
    print(
        "unverifiable: north-dependent orientation, window sill/height compliance, "
        "daylight ratios, scale reliability, and neighbouring-building overlooking."
    )
    print(f"daylight ratio statuses: {results.daylight_ratio_statuses}")
    for warning in results.geometry_warnings[:3]:
        print(f"  warning: {warning[:100]}")

    report = await run_uncertainty_detection(plan, structured)
    print("\n== 3. Uncertainty report ==")
    for item in report.uncertainties:
        print(f"[{item.id}] {item.type} impact={item.impact} confidence={item.confidence}")
        print(f"   {item.description}")
        print(f"   Q: {item.clarification_question}")

    await run_approval_demo(plan, structured, results)
    await run_specialist_failure_demo(plan, structured, results)
    run_plan_failure_demo()
    run_unsupported_claim_demo()


if __name__ == "__main__":
    asyncio.run(main())

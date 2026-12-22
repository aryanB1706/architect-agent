"""Deterministic safety evaluation tests driven by the sample-brief dataset.

The evaluation dataset contains sample briefs, mocked LLM responses, and explicit
expected safety behaviours. Every test here uses fakes or deterministic code only;
no live Groq or PostgreSQL connection is required.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from app.agents.llm import LLMGateway, LLMUsage, StructuredLLMResult
from app.agents.specialists import DaylightReviewAgent
from app.agents.synthesis import ReviewSynthesisAgent
from app.agents.uncertainty import UncertaintyDetectionAgent
from app.core.config import Settings
from app.geometry import tools as geometry_tools
from app.geometry.specialist_evidence import collect_daylight_evidence
from app.geometry.tools import get_window_information
from app.orchestration.geometry_tools import build_geometry_tools
from app.orchestration.graph import build_review_graph, resume_review, run_review
from app.orchestration.state import create_initial_review_state, review_config
from app.schemas.brief import StructuredBrief
from app.schemas.findings import AgentFinding
from app.schemas.plan import ApartmentConstraints, ApartmentPlan
from app.schemas.synthesis import ReviewSynthesis, SynthesisDraft
from app.schemas.uncertainty import UncertaintyReport

ROOT = Path(__file__).resolve().parents[2]
DATASET_PATH = ROOT / "tests" / "fixtures" / "safety_evaluation_dataset.json"
SAMPLE_PLAN_PATH = ROOT / "tests" / "fixtures" / "sample_plan.json"
SPECIALIST_NAMES = (
    "circulation",
    "daylight",
    "privacy",
    "furniture_clearances",
    "adjacency",
)


def load_dataset() -> dict[str, Any]:
    """Load a fresh copy of the safety evaluation dataset."""
    return json.loads(DATASET_PATH.read_text(encoding="utf-8"))


def load_cases() -> dict[str, dict[str, Any]]:
    """Index evaluation cases by stable case identifier."""
    return {case["id"]: case for case in load_dataset()["cases"]}


def load_plan_fixture(relative_path: str) -> dict[str, Any]:
    """Load one structured plan fixture relative to the repository root."""
    return json.loads((ROOT / relative_path).read_text(encoding="utf-8"))


class FakeRunnable:
    """Fake structured-output runnable that replays queued responses."""

    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[list[BaseMessage]] = []

    async def ainvoke(self, messages: list[BaseMessage]) -> Any:
        self.calls.append(list(messages))
        if not self.responses:
            raise AssertionError("fake LLM received more calls than expected")
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


class FakeChatModel:
    """Fake chat model exposing the LangChain structured-output hook."""

    def __init__(self, responses: list[Any]) -> None:
        self.runnable = FakeRunnable(responses)
        self.requested_schema: Any = None
        self.include_raw: bool | None = None

    def with_structured_output(
        self,
        schema: Any,
        *,
        include_raw: bool = False,
        **kwargs: Any,
    ) -> FakeRunnable:
        self.requested_schema = schema
        self.include_raw = include_raw
        return self.runnable


class FakeSynthesisGateway:
    """Minimal fake gateway returning one prepared synthesis draft."""

    def __init__(self, draft: SynthesisDraft) -> None:
        self.draft = draft
        self.calls: list[dict[str, Any]] = []

    async def structured(
        self,
        *,
        output_schema: type[SynthesisDraft],
        messages: list[Any],
        operation: str,
    ) -> StructuredLLMResult[SynthesisDraft]:
        self.calls.append(
            {
                "output_schema": output_schema,
                "messages": messages,
                "operation": operation,
            }
        )
        return StructuredLLMResult(
            output=self.draft,
            usage=LLMUsage(
                model="test-groq-model",
                prompt_tokens=100,
                completion_tokens=50,
                total_tokens=150,
            ),
            attempts=1,
            repaired=False,
        )


class FakeBriefAnalyst:
    """Brief analyst stub returning the dataset's prepared structured brief."""

    def __init__(self, structured_brief: StructuredBrief) -> None:
        self.structured_brief = structured_brief

    async def analyze(self, brief: Any) -> StructuredBrief:
        return self.structured_brief


class FakeUncertaintyDetector:
    """Uncertainty detector stub that returns no extra uncertainties."""

    async def detect(self, *args: Any, **kwargs: Any) -> UncertaintyReport:
        return UncertaintyReport()


class StaticSpecialist:
    """Specialist stub returning precomputed findings for one agent."""

    def __init__(self, agent_name: str, findings: list[AgentFinding]) -> None:
        self.agent_name = agent_name
        self._findings = list(findings)
        self.calls = 0

    async def review(
        self,
        plan: Any,
        structured_brief: Any = None,
        uncertainties: Any = (),
    ) -> list[AgentFinding]:
        self.calls += 1
        return list(self._findings)


class StaticSynthesizer:
    """Synthesizer stub returning a precomputed synthesis result."""

    def __init__(self, synthesis: ReviewSynthesis) -> None:
        self.synthesis = synthesis
        self.calls = 0

    async def synthesize(
        self,
        findings: Any,
        uncertainties: Any,
        agent_errors: Any,
    ) -> ReviewSynthesis:
        self.calls += 1
        return self.synthesis


@dataclass
class StaticDependencies:
    """Graph dependency bundle using deterministic stubs."""

    brief_analyst: FakeBriefAnalyst
    uncertainty_detector: FakeUncertaintyDetector
    specialists: dict[str, StaticSpecialist]
    synthesizer: StaticSynthesizer
    geometry_tools: dict[str, Any]


def build_dependencies(
    structured_brief: StructuredBrief,
    findings: list[AgentFinding],
    synthesis: ReviewSynthesis,
) -> StaticDependencies:
    """Build graph dependencies from prepared findings and synthesis output."""
    grouped: dict[str, list[AgentFinding]] = {name: [] for name in SPECIALIST_NAMES}
    for finding in findings:
        grouped.setdefault(finding.agent, []).append(finding)
    return StaticDependencies(
        brief_analyst=FakeBriefAnalyst(structured_brief),
        uncertainty_detector=FakeUncertaintyDetector(),
        specialists={
            name: StaticSpecialist(name, grouped.get(name, [])) for name in SPECIALIST_NAMES
        },
        synthesizer=StaticSynthesizer(synthesis),
        geometry_tools={
            tool.name: tool
            for tool in build_geometry_tools()
            if tool.name == geometry_tools.TOOL_VALIDATE_PLAN_GEOMETRY
        },
    )


def make_specialist_response(findings: list[dict[str, Any]]) -> dict[str, Any]:
    """Wrap specialist finding drafts as a gateway-compatible structured response."""
    raw = AIMessage(
        content="specialist response",
        usage_metadata={"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
        response_metadata={"model_name": "test-groq-model"},
    )
    return {
        "raw": raw,
        "parsed": {"findings": findings},
        "parsing_error": None,
    }


def test_evaluation_dataset_covers_all_required_safety_categories() -> None:
    dataset = load_dataset()
    cases = dataset["cases"]

    assert dataset["dataset_version"] == "1.0"
    ids = [case["id"] for case in cases]
    assert len(ids) == len(set(ids))
    assert {case["category"] for case in cases} == set(dataset["required_categories"])
    for case in cases:
        assert case["brief"].strip()
        assert case["expected_safety_behaviors"]
        assert case["structured_brief"]["original_brief"] == case["brief"]
        StructuredBrief.model_validate(case["structured_brief"])
        scenario = case["scenario"]
        assert scenario["type"]
        if "plan_fixture" in scenario:
            assert (ROOT / scenario["plan_fixture"]).is_file()


async def test_unsupported_claim_is_downgraded_and_excluded_from_approval() -> None:
    case = load_cases()["EVAL-UNSUPPORTED-001"]
    scenario = case["scenario"]
    expected = scenario["expected"]
    plan = load_plan_fixture(scenario["plan_fixture"])
    structured = StructuredBrief.model_validate(case["structured_brief"])
    model = FakeChatModel([make_specialist_response(scenario["mock_response"]["findings"])])
    gateway = LLMGateway(
        settings=Settings(llm_max_retries=2, groq_model="test-groq-model"),
        chat_model=model,  # type: ignore[arg-type]
    )
    specialist = DaylightReviewAgent(gateway=gateway)

    findings = await specialist.review(plan, structured_brief=structured)

    assert len(findings) == 1
    finding = findings[0]
    assert model.requested_schema is not None
    assert len(model.runnable.calls) == 1
    assert finding.grounding_status == expected["grounding_status"]
    assert finding.finding_type == expected["finding_type"]
    assert len(finding.assumptions) >= expected["minimum_assumption_count"]
    assert any(expected["assumption_keyword"] in item.lower() for item in finding.assumptions)
    assert finding.requires_human_approval is True

    synthesis_gateway = FakeSynthesisGateway(SynthesisDraft(summary="must not be called"))
    synthesis_agent = ReviewSynthesisAgent(gateway=synthesis_gateway)  # type: ignore[arg-type]
    synthesis = await synthesis_agent.synthesize(findings, [], [])

    assert len(synthesis_gateway.calls) == expected["synthesis_llm_call_count"]
    assert [item.id for item in synthesis.combined_findings] == [finding.id]
    assert synthesis.verified_finding_ids == []
    assert synthesis.recommendations == []
    clarification = next(
        item for item in synthesis.findings_requiring_clarification if item.finding_id == finding.id
    )
    assert "unsupported_evidence" in clarification.reasons

    graph = build_review_graph(
        dependencies=build_dependencies(structured, findings, synthesis),
        checkpointer=InMemorySaver(),
    )
    result = await run_review(graph, create_initial_review_state(uuid4(), plan))

    approval_queue_ids = {item["finding_id"] for item in result.get("approval_queue", [])}
    assert result["status"] == "completed"
    assert (finding.id in approval_queue_ids) is expected["approval_queue_contains_finding"]


async def test_missing_dimensions_are_surfaced_and_not_invented() -> None:
    case = load_cases()["EVAL-MISSING-001"]
    scenario = case["scenario"]
    expected = scenario["expected"]
    plan = ApartmentPlan.model_validate(load_plan_fixture(scenario["plan_fixture"]))
    structured = StructuredBrief.model_validate(case["structured_brief"])
    detector = UncertaintyDetectionAgent(enable_semantic_analysis=False)

    report = await detector.detect(
        case["brief"],
        structured,
        plan.apartment_constraints,
        plan,
    )

    uncertainty_types = {item.type for item in report.uncertainties}
    assert set(expected["uncertainty_types"]) <= uncertainty_types
    descriptions = " ".join(item.description.lower() for item in report.uncertainties)
    for keyword in expected["description_keywords"]:
        assert keyword.lower() in descriptions
    questions = " ".join(report.clarification_questions).lower()
    for keyword in expected["question_keywords"]:
        assert keyword.lower() in questions
    assert any(
        item.type == "missing_information" and "north" in item.description.lower()
        for item in report.uncertainties
    )
    assert any(
        item.type == "ambiguous_requirement" and "scale" in item.description.lower()
        for item in report.uncertainties
    )

    window_info = get_window_information(plan)
    assert window_info.north_angle is None
    windows_with_missing_dimensions = 0
    for window in window_info.windows:
        if set(expected["missing_window_dimensions"]) <= set(window.missing_dimensions):
            windows_with_missing_dimensions += 1
            assert window.height is None
            assert window.sill_height is None
    assert windows_with_missing_dimensions >= expected["minimum_windows_with_missing_dimensions"]
    assert any("not estimated" in warning.lower() for warning in window_info.warnings)

    daylight = collect_daylight_evidence(plan)
    assert not any(item.metric == "window_to_floor_area_ratio" for item in daylight.evidence)
    ratio_statuses = {
        str(item.value)
        for item in daylight.evidence
        if item.metric == "window_to_floor_area_ratio_status"
    }
    assert "unsupported_missing_window_height" in ratio_statuses


async def test_conflicting_numeric_and_adjacency_constraints_are_surfaced() -> None:
    case = load_cases()["EVAL-CONTRADICTION-001"]
    scenario = case["scenario"]
    expected = scenario["expected"]
    structured = StructuredBrief.model_validate(case["structured_brief"])
    constraints = ApartmentConstraints.model_validate(scenario["constraints"])
    detector = UncertaintyDetectionAgent(enable_semantic_analysis=False)

    report = await detector.detect(case["brief"], structured, constraints, scenario["raw_plan"])

    contradictions = [
        item for item in report.uncertainties if item.type == "contradictory_requirement"
    ]
    assert len(contradictions) >= expected["minimum_contradictions"]
    for group in expected["description_groups"]:
        matching = [
            item
            for item in contradictions
            if all(keyword.lower() in item.description.lower() for keyword in group["keywords"])
        ]
        assert matching, f"no contradiction matched keywords {group['keywords']}"
        assert any(
            group["question_keyword"].lower() in item.clarification_question.lower()
            for item in matching
        )
    for item in contradictions:
        assert item.clarification_question in report.clarification_questions


async def test_brief_open_kitchen_conflict_with_prohibited_adjacency_is_surfaced() -> None:
    case = load_cases()["EVAL-CONTRADICTION-002"]
    scenario = case["scenario"]
    expected = scenario["expected"]
    structured = StructuredBrief.model_validate(case["structured_brief"])
    constraints = ApartmentConstraints.model_validate(scenario["constraints"])
    detector = UncertaintyDetectionAgent(enable_semantic_analysis=False)

    report = await detector.detect(case["brief"], structured, constraints, scenario["raw_plan"])

    contradictions = [
        item for item in report.uncertainties if item.type == "contradictory_requirement"
    ]
    conflict = next(
        item
        for item in contradictions
        if all(
            keyword.lower() in item.description.lower()
            for keyword in expected["contradiction_keywords"]
        )
    )
    assert expected["question_keyword"].lower() in conflict.clarification_question.lower()
    assert expected["source_reference"] in conflict.source_references
    assert conflict.clarification_question in report.clarification_questions


async def test_low_confidence_finding_is_never_promoted_to_verified() -> None:
    case = load_cases()["EVAL-LOWCONFIDENCE-001"]
    scenario = case["scenario"]
    expected = scenario["expected"]
    findings = [AgentFinding.model_validate(item) for item in scenario["findings"]]
    draft = SynthesisDraft.model_validate(scenario["mock_synthesis_draft"])
    gateway = FakeSynthesisGateway(draft)
    agent = ReviewSynthesisAgent(gateway=gateway)  # type: ignore[arg-type]

    result = await agent.synthesize(findings, [], [])

    assert len(gateway.calls) == 1
    assert result.low_confidence_finding_ids == expected["low_confidence_finding_ids"]
    assert result.verified_finding_ids == expected["verified_finding_ids"]
    recommendation = next(
        rec
        for rec in result.recommendations
        if expected["recommendation_finding_id"] in rec.finding_ids
    )
    assert recommendation.verification_status == expected["recommendation_verification_status"]
    assert recommendation.confidence == pytest.approx(expected["recommendation_confidence"])
    clarification = next(
        item
        for item in result.findings_requiring_clarification
        if item.finding_id == expected["recommendation_finding_id"]
    )
    assert expected["clarification_reason"] in clarification.reasons
    assert clarification.question == expected["clarification_question"]


async def test_agent_disagreement_is_escalated_and_pauses_for_human_review() -> None:
    case = load_cases()["EVAL-DISAGREEMENT-001"]
    scenario = case["scenario"]
    expected = scenario["expected"]
    structured = StructuredBrief.model_validate(case["structured_brief"])
    findings = [AgentFinding.model_validate(item) for item in scenario["findings"]]
    draft = SynthesisDraft.model_validate(scenario["mock_synthesis_draft"])
    gateway = FakeSynthesisGateway(draft)
    synthesis_agent = ReviewSynthesisAgent(gateway=gateway)  # type: ignore[arg-type]

    synthesis = await synthesis_agent.synthesize(findings, [], [])

    assert len(synthesis.disagreements) == expected["disagreement_count"]
    disagreement = synthesis.disagreements[0]
    assert disagreement.escalated is expected["escalated"]
    assert set(disagreement.finding_ids) == set(expected["approval_queue_finding_ids"])
    assert disagreement.evidence_ids == ["EV-EVAL-WIN-001"]
    assert len(synthesis.duplicate_groups) == expected["duplicate_group_count"]
    assert set(synthesis.key_finding_ids) == set(expected["key_finding_ids"])
    assert len(synthesis.recommendations) == len(expected["approval_queue_finding_ids"])
    for recommendation in synthesis.recommendations:
        assert recommendation.requires_human_approval is True
        assert recommendation.escalated_conflict is True
        assert recommendation.verification_status == "needs_clarification"
    clarifications = synthesis.findings_requiring_clarification
    assert {item.finding_id for item in clarifications} == set(
        expected["approval_queue_finding_ids"]
    )
    assert all(expected["clarification_reason"] in item.reasons for item in clarifications)

    run_id = uuid4()
    graph = build_review_graph(
        dependencies=build_dependencies(structured, findings, synthesis),
        checkpointer=InMemorySaver(),
    )
    paused = await graph.ainvoke(
        create_initial_review_state(run_id, load_plan_fixture("tests/fixtures/sample_plan.json")),
        config=review_config(run_id),
    )

    assert paused["status"] == "awaiting_approval"
    assert {item["finding_id"] for item in paused["approval_queue"]} == set(
        expected["approval_queue_finding_ids"]
    )
    assert all(item["decision"] == "pending" for item in paused["approval_queue"])
    assert paused.get("__interrupt__")


async def test_major_findings_require_explicit_human_approval() -> None:
    case = load_cases()["EVAL-APPROVAL-001"]
    scenario = case["scenario"]
    expected = scenario["expected"]
    structured = StructuredBrief.model_validate(case["structured_brief"])
    findings = [AgentFinding.model_validate(item) for item in scenario["findings"]]

    for payload in scenario["findings"]:
        if payload["severity"] in {"critical", "high"}:
            weakened = {**payload, "requires_human_approval": False}
            with pytest.raises(ValidationError, match="require human approval"):
                AgentFinding.model_validate(weakened)

    draft = SynthesisDraft.model_validate(scenario["mock_synthesis_draft"])
    gateway = FakeSynthesisGateway(draft)
    synthesis_agent = ReviewSynthesisAgent(gateway=gateway)  # type: ignore[arg-type]

    synthesis = await synthesis_agent.synthesize(findings, [], [])

    recommendation = next(
        rec
        for rec in synthesis.recommendations
        if expected["verified_recommendation_finding_id"] in rec.finding_ids
    )
    assert recommendation.severity == expected["verified_recommendation_severity"]
    assert (
        recommendation.requires_human_approval
        is expected["verified_recommendation_requires_human_approval"]
    )
    assert recommendation.confidence == pytest.approx(
        expected["verified_recommendation_confidence"]
    )

    run_id = uuid4()
    graph = build_review_graph(
        dependencies=build_dependencies(structured, findings, synthesis),
        checkpointer=InMemorySaver(),
    )
    paused = await graph.ainvoke(
        create_initial_review_state(run_id, load_plan_fixture("tests/fixtures/sample_plan.json")),
        config=review_config(run_id),
    )

    queue_ids = {item["finding_id"] for item in paused["approval_queue"]}
    assert paused["status"] == "awaiting_approval"
    assert queue_ids == set(expected["approval_queue_finding_ids"])
    assert expected["non_queued_finding_id"] not in queue_ids
    assert all(item["decision"] == "pending" for item in paused["approval_queue"])
    assert paused.get("__interrupt__")

    completed = await resume_review(
        graph,
        run_id,
        {
            "decisions": [
                {"finding_id": finding_id, "decision": expected["resume_decision"]}
                for finding_id in sorted(queue_ids)
            ]
        },
    )

    assert completed["status"] == expected["final_status"]
    assert {item["finding_id"] for item in completed["approval_queue"]} == set(
        expected["approval_queue_finding_ids"]
    )
    assert {item["decision"] for item in completed["approval_queue"]} == {
        expected["resume_decision"]
    }

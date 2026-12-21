"""Unit tests for the five specialist review agents with mocked LLM responses."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage

from app.agents.llm import LLMGateway
from app.agents.specialists import (
    AdjacencyReviewAgent,
    CirculationReviewAgent,
    DaylightReviewAgent,
    FurnitureClearanceReviewAgent,
    PrivacyReviewAgent,
    SpecialistReviewOutput,
)
from app.agents.specialists.base import SpecialistAgent
from app.core.config import Settings
from app.geometry.specialist_evidence import (
    SpecialistEvidenceBundle,
    collect_adjacency_evidence,
    collect_circulation_evidence,
    collect_daylight_evidence,
    collect_furniture_clearance_evidence,
    collect_privacy_evidence,
)
from app.schemas.evidence import Evidence

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "sample_plan.json"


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


def load_sample_plan() -> dict[str, Any]:
    """Load a fresh mutable copy of the sample plan fixture."""
    data: dict[str, Any] = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    return data


def make_raw_message() -> AIMessage:
    """Create a fake AI message carrying token usage metadata."""
    return AIMessage(
        content="specialist response",
        usage_metadata={"input_tokens": 150, "output_tokens": 100, "total_tokens": 250},
        response_metadata={"model_name": "test-groq-model"},
    )


def make_response(findings: list[dict[str, Any]]) -> dict[str, Any]:
    """Wrap finding drafts as a gateway-compatible structured response."""
    return {
        "raw": make_raw_message(),
        "parsed": {"findings": findings},
        "parsing_error": None,
    }


def make_agent(
    agent_cls: type[SpecialistAgent],
    responses: list[Any],
) -> tuple[SpecialistAgent, FakeChatModel]:
    """Build one specialist agent backed by a fake chat model."""
    model = FakeChatModel(responses)
    settings = Settings(llm_max_retries=2, groq_model="test-groq-model")
    gateway = LLMGateway(settings=settings, chat_model=model)  # type: ignore[arg-type]
    return agent_cls(gateway=gateway), model


def find_evidence(
    bundle: SpecialistEvidenceBundle,
    metric: str,
    *,
    subject: str | None = None,
) -> Evidence:
    """Return one evidence record matching metric and optional subject."""
    matches = [
        item
        for item in bundle.evidence
        if item.metric == metric and (subject is None or subject in item.subject_ids)
    ]
    assert matches, f"no evidence for metric={metric!r} subject={subject!r}"
    return matches[0]


def draft_finding(
    *,
    title: str,
    description: str,
    evidence_ids: list[str],
    severity: str = "medium",
    confidence: float = 0.8,
    finding_type: str = "potential_risk",
    assumptions: list[str] | None = None,
    requires_human_approval: bool = False,
) -> dict[str, Any]:
    """Build a complete specialist finding draft payload."""
    return {
        "title": title,
        "description": description,
        "severity": severity,
        "confidence": confidence,
        "finding_type": finding_type,
        "evidence_ids": evidence_ids,
        "assumptions": assumptions or [],
        "recommendation": {
            "title": f"Review: {title}",
            "description": "Confirm the layout intent and adjust the design if needed.",
        },
        "requires_human_approval": requires_human_approval,
    }


async def test_circulation_agent_returns_grounded_potential_risk() -> None:
    plan = load_sample_plan()
    bundle = collect_circulation_evidence(plan)
    count = find_evidence(bundle, "room_connection_count", subject="room-primary")
    door = find_evidence(bundle, "door_width", subject="door-living-primary")
    assert count.value == 1
    assert door.value == 900
    response = make_response(
        [
            draft_finding(
                title="Primary bedroom depends on one declared connection",
                description=(
                    "The primary bedroom has one declared door connection to the Living "
                    "area, which may concentrate access through that space."
                ),
                evidence_ids=[count.id, door.id],
                assumptions=["Declared door records are complete."],
            )
        ]
    )
    agent, model = make_agent(CirculationReviewAgent, [response])

    findings = await agent.review(plan)

    assert model.requested_schema is SpecialistReviewOutput
    assert model.include_raw is True
    assert len(findings) == 1
    finding = findings[0]
    assert finding.id.startswith("FND-CIRCULATION-")
    assert finding.agent == "circulation"
    assert finding.category == "circulation"
    assert finding.claim.startswith("The primary bedroom has one declared door")
    assert finding.evidence_ids == [count.id, door.id]
    assert finding.recommendation.evidence_ids == [count.id, door.id]
    assert finding.assumptions == ["Assumption: Declared door records are complete."]
    assert finding.finding_type == "potential_risk"
    assert finding.grounding_status == "supported"
    assert finding.requires_human_approval is False
    call_messages = model.runnable.calls[0]
    assert "Circulation Review Agent" in str(call_messages[0].content)
    assert count.id in str(call_messages[1].content)


def test_daylight_ratio_is_only_built_from_complete_window_heights() -> None:
    sample = load_sample_plan()
    incomplete = collect_daylight_evidence(sample)
    assert not any(item.metric == "window_to_floor_area_ratio" for item in incomplete.evidence)

    complete = load_sample_plan()
    for level in complete["levels"]:
        for window in level["windows"]:
            window["height_mm"] = 1200
            window["sill_height_mm"] = 900
    bundle = collect_daylight_evidence(complete)

    ratio = find_evidence(bundle, "window_to_floor_area_ratio", subject="room-living")
    assert ratio.unit == "ratio"
    assert ratio.value == pytest.approx((1800 * 1200) / 21_000_000)


async def test_daylight_agent_flags_missing_window_data_without_ratio() -> None:
    plan = load_sample_plan()
    bundle = collect_daylight_evidence(plan)
    width = find_evidence(bundle, "window_width", subject="win-living-south")
    height_available = find_evidence(
        bundle,
        "window_height_available",
        subject="win-living-south",
    )
    ratio_status = find_evidence(
        bundle,
        "window_to_floor_area_ratio_status",
        subject="room-living",
    )
    assert height_available.value is False
    assert ratio_status.value == "unsupported_missing_window_height"
    assert not any(item.metric == "window_to_floor_area_ratio" for item in bundle.evidence)
    response = make_response(
        [
            draft_finding(
                title="Daylight performance cannot be verified for Living",
                description=(
                    "The declared living-room window lacks height and sill-height data, so "
                    "the window-to-floor ratio and daylight performance cannot be verified."
                ),
                evidence_ids=[width.id, height_available.id, ratio_status.id],
                confidence=0.9,
                assumptions=["The declared window record is the complete opening list."],
            )
        ]
    )
    agent, model = make_agent(DaylightReviewAgent, [response])

    findings = await agent.review(plan)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.agent == "daylight"
    assert finding.category == "daylight"
    assert finding.finding_type == "potential_risk"
    assert finding.grounding_status == "supported"
    assert finding.evidence_ids == [width.id, height_available.id, ratio_status.id]
    call_messages = model.runnable.calls[0]
    assert "Daylight Review Agent" in str(call_messages[0].content)
    user_prompt = str(call_messages[1].content)
    assert "no ratio was estimated" in user_prompt
    assert ratio_status.id in user_prompt


async def test_privacy_agent_requires_approval_for_high_severity_direct_door() -> None:
    plan = load_sample_plan()
    bundle = collect_privacy_evidence(plan)
    direct_door = find_evidence(
        bundle,
        "direct_door_connection",
        subject="door-living-primary",
    )
    window = find_evidence(bundle, "window_orientation", subject="win-living-south")
    assert {"room-primary", "room-living"}.issubset(direct_door.subject_ids)
    response = make_response(
        [
            draft_finding(
                title="Primary bedroom opens directly onto Living",
                description=(
                    "A declared door directly connects the primary bedroom and Living, "
                    "creating a potential visual-privacy risk that needs confirmation."
                ),
                evidence_ids=[direct_door.id, window.id],
                severity="high",
                finding_type="potential_risk",
                assumptions=["Door and window records reflect the intended layout."],
                requires_human_approval=True,
            )
        ]
    )
    agent, model = make_agent(PrivacyReviewAgent, [response])

    findings = await agent.review(plan)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.agent == "privacy"
    assert finding.category == "privacy"
    assert finding.severity == "high"
    assert finding.finding_type == "potential_risk"
    assert finding.requires_human_approval is True
    assert finding.grounding_status == "supported"
    call_messages = model.runnable.calls[0]
    assert "Privacy Review Agent" in str(call_messages[0].content)
    assert "sightline" in str(call_messages[0].content)


async def test_furniture_agent_returns_verified_clearance_failure() -> None:
    plan = load_sample_plan()
    bundle = collect_furniture_clearance_evidence(plan)
    available = find_evidence(bundle, "available_clearance", subject="furn-sofa")
    required = find_evidence(bundle, "required_clearance", subject="furn-sofa")
    compliance = find_evidence(
        bundle,
        "furniture_clearance_compliance",
        subject="furn-sofa",
    )
    assert available.value == 200
    assert required.value == 600
    assert compliance.value == "fail"
    response = make_response(
        [
            draft_finding(
                title="Sofa clearance is below the supplied requirement",
                description=(
                    "The sofa has 200 mm of measured clearance against a supplied 600 mm "
                    "requirement, so the deterministic clearance check fails."
                ),
                evidence_ids=[available.id, required.id, compliance.id],
                severity="high",
                confidence=0.96,
                finding_type="verified",
                requires_human_approval=True,
            )
        ]
    )
    agent, model = make_agent(FurnitureClearanceReviewAgent, [response])

    findings = await agent.review(plan)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.agent == "furniture_clearances"
    assert finding.category == "furniture_clearances"
    assert finding.finding_type == "verified"
    assert finding.grounding_status == "supported"
    assert finding.requires_human_approval is True
    assert finding.assumptions == []
    assert finding.evidence_ids == [available.id, required.id, compliance.id]
    call_messages = model.runnable.calls[0]
    assert "Furniture Clearance Review Agent" in str(call_messages[0].content)
    assert "Door swing geometry" in str(call_messages[1].content)


async def test_adjacency_agent_reports_prohibited_direct_access_violation() -> None:
    plan = load_sample_plan()
    bundle = collect_adjacency_evidence(plan)
    status = find_evidence(bundle, "adjacency_requirement_status", subject="A2")
    direct_access = find_evidence(
        bundle,
        "adjacency_requirement_direct_access",
        subject="A2",
    )
    satisfied = find_evidence(bundle, "adjacency_requirement_status", subject="A1")
    assert status.value == "violated"
    assert direct_access.value is True
    assert satisfied.value == "satisfied"
    response = make_response(
        [
            draft_finding(
                title="Primary bedroom has prohibited direct access to Living",
                description=(
                    "Adjacency requirement A2 prohibits direct access between the primary "
                    "bedroom and Living, but a declared door directly connects them."
                ),
                evidence_ids=[status.id, direct_access.id],
                severity="high",
                confidence=0.95,
                finding_type="verified",
                requires_human_approval=True,
            )
        ]
    )
    agent, model = make_agent(AdjacencyReviewAgent, [response])

    findings = await agent.review(plan)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.agent == "adjacency"
    assert finding.category == "adjacency"
    assert finding.finding_type == "verified"
    assert finding.grounding_status == "supported"
    assert finding.requires_human_approval is True
    assert finding.evidence_ids == [status.id, direct_access.id]
    call_messages = model.runnable.calls[0]
    assert "Adjacency Review Agent" in str(call_messages[0].content)
    assert status.id in str(call_messages[1].content)


async def test_fabricated_evidence_is_marked_unsupported_and_downgraded() -> None:
    plan = load_sample_plan()
    response = make_response(
        [
            draft_finding(
                title="Unsupported daylight claim",
                description="The room receives insufficient daylight.",
                evidence_ids=["EV-FAKE-000000"],
                confidence=0.9,
                finding_type="verified",
            )
        ]
    )
    agent, _ = make_agent(DaylightReviewAgent, [response])

    findings = await agent.review(plan)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.grounding_status == "unsupported"
    assert finding.finding_type == "potential_risk"
    assert finding.evidence_ids == ["EV-FAKE-000000"]
    assert any("could not be fully verified" in item for item in finding.assumptions)


async def test_agent_without_category_evidence_skips_llm_call() -> None:
    plan = load_sample_plan()
    plan["levels"][0]["furniture"] = []
    agent, model = make_agent(FurnitureClearanceReviewAgent, [])

    findings = await agent.review(plan)

    assert findings == []
    assert model.runnable.calls == []


async def test_finding_ids_are_deterministic_for_same_plan_and_draft() -> None:
    plan = load_sample_plan()
    bundle = collect_furniture_clearance_evidence(plan)
    compliance = find_evidence(
        bundle,
        "furniture_clearance_compliance",
        subject="furn-sofa",
    )
    response = make_response(
        [
            draft_finding(
                title="Sofa clearance failure",
                description="The supplied requirement is not met.",
                evidence_ids=[compliance.id],
                finding_type="verified",
            )
        ]
    )
    first_agent, _ = make_agent(FurnitureClearanceReviewAgent, [response])
    second_agent, _ = make_agent(FurnitureClearanceReviewAgent, [response])

    first = await first_agent.review(plan)
    second = await second_agent.review(plan)

    assert first[0].id == second[0].id
    assert first[0].id.startswith("FND-FURNITURE_CLEARANCES-")


def test_prompt_versions_are_unique_for_all_five_agents() -> None:
    agent_classes: tuple[type[SpecialistAgent], ...] = (
        CirculationReviewAgent,
        DaylightReviewAgent,
        PrivacyReviewAgent,
        FurnitureClearanceReviewAgent,
        AdjacencyReviewAgent,
    )

    assert len({agent_cls.prompt_version for agent_cls in agent_classes}) == 5
    assert len({agent_cls.agent_name for agent_cls in agent_classes}) == 5


@pytest.mark.parametrize(
    ("collection", "category"),
    [
        (collect_circulation_evidence, "circulation"),
        (collect_daylight_evidence, "daylight"),
        (collect_privacy_evidence, "privacy"),
        (collect_furniture_clearance_evidence, "furniture_clearances"),
        (collect_adjacency_evidence, "adjacency"),
    ],
)
def test_collected_evidence_is_category_scoped(
    collection: Any,
    category: str,
) -> None:
    bundle: SpecialistEvidenceBundle = collection(load_sample_plan())

    assert bundle.evidence
    assert bundle.category == category
    assert all(item.category == category for item in bundle.evidence)
    assert len({item.id for item in bundle.evidence}) == len(bundle.evidence)

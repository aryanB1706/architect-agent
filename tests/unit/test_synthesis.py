"""Unit tests for ReviewSynthesisAgent with mocked LLM responses."""

from __future__ import annotations

from typing import Any

import pytest

from app.agents.llm import LLMUsage, StructuredLLMResult
from app.agents.prompts.synthesis import SYNTHESIS_PROMPT_VERSION
from app.agents.synthesis import ReviewSynthesisAgent
from app.schemas.findings import AgentFinding, Recommendation
from app.schemas.synthesis import (
    ClarificationItemDraft,
    DisagreementDraft,
    DuplicateGroupDraft,
    RecommendationDraft,
    SynthesisDraft,
)
from app.schemas.uncertainty import Uncertainty


class FakeGateway:
    """Minimal fake LLM gateway returning a queued structured draft."""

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


def make_finding(
    finding_id: str,
    agent: str,
    category: str,
    evidence_ids: list[str],
    *,
    severity: str = "medium",
    confidence: float = 0.85,
    title: str | None = None,
    claim: str | None = None,
    finding_type: str = "potential_risk",
    grounding_status: str = "supported",
    assumptions: list[str] | None = None,
    requires_human_approval: bool | None = None,
) -> AgentFinding:
    approval = (
        (severity in {"critical", "high"})
        if requires_human_approval is None
        else requires_human_approval
    )
    return AgentFinding(
        id=finding_id,
        agent=agent,
        category=category,
        severity=severity,
        title=title or f"{agent} finding {finding_id}",
        claim=claim or f"{agent} observed a condition.",
        evidence_ids=evidence_ids,
        recommendation=Recommendation(
            title=f"Review {finding_id}",
            description=f"Review evidence for {finding_id}.",
            evidence_ids=evidence_ids,
        ),
        confidence=confidence,
        requires_human_approval=approval,
        assumptions=assumptions or [],
        finding_type=finding_type,
        grounding_status=grounding_status,
    )


def make_uncertainty() -> Uncertainty:
    return Uncertainty(
        id="UNC-001",
        description="North direction is missing.",
        type="missing_information",
        impact="high",
        confidence=0.9,
        clarification_question="Which direction is north on the plan?",
    )


@pytest.mark.asyncio
async def test_no_supported_findings_skips_llm_call_and_preserves_unsupported() -> None:
    unsupported = make_finding(
        "FND-1",
        "daylight",
        "daylight",
        ["EV-daylight-001"],
        confidence=0.4,
        grounding_status="unsupported",
    )
    gateway = FakeGateway(SynthesisDraft(summary="should not be called"))
    agent = ReviewSynthesisAgent(gateway=gateway)  # type: ignore[arg-type]

    result = await agent.synthesize([unsupported], [make_uncertainty()], [])

    assert gateway.calls == []
    assert result.summary == "No supported specialist findings were produced."
    assert result.key_finding_ids == []
    assert result.disagreements == []
    assert [item.id for item in result.combined_findings] == ["FND-1"]
    assert result.prioritized_finding_ids == ["FND-1"]
    assert result.low_confidence_finding_ids == ["FND-1"]
    assert result.verified_finding_ids == []
    assert result.findings_requiring_clarification[0].finding_id == "FND-1"
    assert "unsupported_evidence" in result.findings_requiring_clarification[0].reasons
    assert "low_confidence" in result.findings_requiring_clarification[0].reasons


@pytest.mark.asyncio
async def test_no_supported_findings_mentions_agent_errors() -> None:
    gateway = FakeGateway(SynthesisDraft(summary="should not be called"))
    agent = ReviewSynthesisAgent(gateway=gateway)  # type: ignore[arg-type]

    result = await agent.synthesize([], [], [{"agent": "daylight", "code": "specialist_failed"}])

    assert gateway.calls == []
    assert "one or more agents failed" in result.summary


@pytest.mark.asyncio
async def test_combines_all_five_specialists_and_prioritizes_by_severity() -> None:
    findings = [
        make_finding("FND-ADJ", "adjacency", "adjacency", ["EV-adj-1"], severity="low"),
        make_finding("FND-CIR", "circulation", "circulation", ["EV-cir-1"], severity="critical"),
        make_finding("FND-PRV", "privacy", "privacy", ["EV-prv-1"], severity="high"),
        make_finding("FND-DAY", "daylight", "daylight", ["EV-day-1"], severity="medium"),
        make_finding(
            "FND-FUR",
            "furniture_clearances",
            "furniture_clearances",
            ["EV-fur-1"],
            severity="high",
            confidence=0.95,
        ),
    ]
    gateway = FakeGateway(SynthesisDraft(summary="Combined all five specialist reviews."))
    agent = ReviewSynthesisAgent(gateway=gateway)  # type: ignore[arg-type]

    result = await agent.synthesize(findings, [], [])

    assert SYNTHESIS_PROMPT_VERSION == "review-synthesis.v2"
    assert gateway.calls[0]["operation"] == "review_synthesis"
    assert result.prioritized_finding_ids == [
        "FND-CIR",
        "FND-FUR",
        "FND-PRV",
        "FND-DAY",
        "FND-ADJ",
    ]
    assert len(result.recommendations) == 5
    # Verify every mandatory recommendation field is populated and high/critical need approval.
    by_rec_finding = {rec.finding_ids[0]: rec for rec in result.recommendations}
    assert by_rec_finding["FND-CIR"].requires_human_approval is True
    assert by_rec_finding["FND-PRV"].requires_human_approval is True
    assert by_rec_finding["FND-ADJ"].requires_human_approval is False
    for rec in result.recommendations:
        assert rec.problem
        assert rec.design_consequence
        assert rec.supporting_evidence
        assert rec.suggested_next_action
        assert 0 <= rec.confidence <= 1


@pytest.mark.asyncio
async def test_detects_duplicate_findings_via_llm_and_deterministic_fallback() -> None:
    circ = make_finding(
        "FND-CIR-1",
        "circulation",
        "circulation",
        ["EV-door-1"],
        severity="high",
        title="Narrow entry door",
        claim="Entry door clearance is below expected comfort width.",
    )
    adj = make_finding(
        "FND-ADJ-1",
        "adjacency",
        "adjacency",
        ["EV-door-1"],
        severity="medium",
        title="Narrow entry door!",
        claim="Entry door restricts movement between foyer and living area.",
    )
    prv_a = make_finding(
        "FND-PRV-1",
        "privacy",
        "privacy",
        ["EV-shared-1"],
        severity="medium",
        title="Direct bathroom sightline",
    )
    prv_b = make_finding(
        "FND-PRV-2",
        "privacy",
        "privacy",
        ["EV-shared-1"],
        severity="low",
        title="Potential sightline from living room",
    )
    draft = SynthesisDraft(
        summary="Detected duplicate findings across specialists.",
        duplicate_groups=[
            DuplicateGroupDraft(
                canonical_finding_id="FND-PRV-2",  # lower priority; agent picks canonical
                finding_ids=["FND-PRV-1", "FND-PRV-2"],
                shared_evidence_ids=["EV-shared-1"],
                reason="Both findings flag the same living-room-to-bathroom exposure.",
            )
        ],
    )
    gateway = FakeGateway(draft)
    agent = ReviewSynthesisAgent(gateway=gateway)  # type: ignore[arg-type]

    result = await agent.synthesize([circ, adj, prv_a, prv_b], [], [])

    # All four original findings stay preserved in combined_findings.
    assert set(result.prioritized_finding_ids) == {
        "FND-CIR-1",
        "FND-ADJ-1",
        "FND-PRV-1",
        "FND-PRV-2",
    }
    assert len(result.duplicate_groups) == 2
    by_members = {tuple(group.finding_ids): group for group in result.duplicate_groups}
    # Deterministic fallback caught the identical normalized title + evidence pair.
    door_group = by_members[("FND-ADJ-1", "FND-CIR-1")]
    assert door_group.id.startswith("DUP-")
    assert door_group.canonical_finding_id == "FND-CIR-1"
    assert door_group.shared_evidence_ids == ["EV-door-1"]
    # LLM-proposed group had canonical promoted to the higher-severity finding.
    privacy_group = by_members[("FND-PRV-1", "FND-PRV-2")]
    assert privacy_group.canonical_finding_id == "FND-PRV-1"
    # Non-canonical duplicates do not generate redundant recommendations.
    recommended_ids = {fid for rec in result.recommendations for fid in rec.finding_ids}
    assert recommended_ids == {"FND-CIR-1", "FND-PRV-1"}


@pytest.mark.asyncio
async def test_conflicts_preserved_escalated_and_never_merged_as_duplicates() -> None:
    privacy = make_finding(
        "FND-PRV",
        "privacy",
        "privacy",
        ["EV-win-1"],
        severity="medium",
        title="Screen west window",
        claim="Direct opening reduces bedroom privacy.",
    )
    daylight = make_finding(
        "FND-DAY",
        "daylight",
        "daylight",
        ["EV-win-1"],
        severity="medium",
        title="Screen west window",
        claim="Keep glazing unobstructed to preserve daylight.",
    )
    draft = SynthesisDraft(
        summary="Privacy and daylight disagree on west window treatment.",
        key_finding_ids=["FND-PRV"],  # intentionally omits FND-DAY
        duplicate_groups=[
            DuplicateGroupDraft(
                canonical_finding_id="FND-PRV",
                finding_ids=["FND-PRV", "FND-DAY"],
                shared_evidence_ids=["EV-win-1"],
                reason="Mistakenly grouped conflicting findings as duplicates.",
            )
        ],
        disagreements=[
            DisagreementDraft(
                description="Privacy recommends screening while daylight recommends open glazing.",
                finding_ids=["FND-PRV", "FND-DAY"],
                evidence_ids=["EV-win-1"],
                evidence_explanation="EV-win-1 places the only bedroom window on the west wall.",
                tradeoff="Privacy versus daylight penetration.",
                alternatives=["Install operable louvers", "Use translucent glazing"],
                resolution_status="unresolved",
                resolution_summary="Client preference required before choosing window treatment.",
            )
        ],
    )
    gateway = FakeGateway(draft)
    agent = ReviewSynthesisAgent(gateway=gateway)  # type: ignore[arg-type]

    result_one = await agent.synthesize([privacy, daylight], [], [])
    result_two = await agent.synthesize([privacy, daylight], [], [])

    # Both sides preserved everywhere; duplicate group rejected due to conflict guard.
    assert result_one.duplicate_groups == []
    assert set(result_one.key_finding_ids) == {"FND-PRV", "FND-DAY"}
    assert set(result_one.prioritized_finding_ids) == {"FND-PRV", "FND-DAY"}
    assert len(result_one.disagreements) == 1
    disagreement = result_one.disagreements[0]
    assert disagreement.id.startswith("DIS-")
    assert disagreement.id == result_two.disagreements[0].id
    assert disagreement.escalated is True
    assert disagreement.escalation_reason
    assert disagreement.evidence_explanation.startswith("EV-win-1")
    assert result_one.escalated_conflict_ids == [disagreement.id]

    # Both conflicting medium findings are escalated to require human approval and clarification.
    assert len(result_one.recommendations) == 2
    for rec in result_one.recommendations:
        assert rec.escalated_conflict is True
        assert rec.requires_human_approval is True
        assert rec.verification_status == "needs_clarification"
    clarification_ids = {item.finding_id for item in result_one.findings_requiring_clarification}
    assert clarification_ids == {"FND-PRV", "FND-DAY"}
    for item in result_one.findings_requiring_clarification:
        assert "unresolved_conflict" in item.reasons


@pytest.mark.asyncio
async def test_low_confidence_findings_are_never_treated_as_verified_facts() -> None:
    low_conf = make_finding(
        "FND-LOW",
        "daylight",
        "daylight",
        ["EV-win-1"],
        severity="low",
        confidence=0.45,
        finding_type="verified",
        grounding_status="supported",
    )
    high_conf_verified = make_finding(
        "FND-VER",
        "furniture_clearances",
        "furniture_clearances",
        ["EV-fur-1"],
        severity="medium",
        confidence=0.92,
        finding_type="verified",
        grounding_status="supported",
    )
    draft = SynthesisDraft(
        summary="Draft attempts to mark low-confidence finding verified.",
        recommendations=[
            RecommendationDraft(
                title="Adjust glazing assumption",
                problem="Low-confidence daylight estimate.",
                design_consequence="May misstate available daylight.",
                supporting_evidence=["EV-win-1"],
                severity="low",
                confidence=0.95,  # inflated above finding confidence (0.45)
                suggested_next_action="Verify window dimensions and north arrow.",
                requires_human_approval=False,
                finding_ids=["FND-LOW"],
                verification_status="verified",  # must be downgraded
            )
        ],
        clarifications=[
            ClarificationItemDraft(
                finding_id="FND-LOW",
                question="Can you confirm the exact window sill height?",
                reasons=["missing_sill_height"],
            )
        ],
    )
    gateway = FakeGateway(draft)
    agent = ReviewSynthesisAgent(gateway=gateway)  # type: ignore[arg-type]

    result = await agent.synthesize([low_conf, high_conf_verified], [], [])

    assert result.low_confidence_finding_ids == ["FND-LOW"]
    assert result.verified_finding_ids == ["FND-VER"]
    rec_by_finding = {rec.finding_ids[0]: rec for rec in result.recommendations}
    assert rec_by_finding["FND-LOW"].verification_status == "needs_clarification"
    assert rec_by_finding["FND-LOW"].confidence == pytest.approx(0.45)
    assert rec_by_finding["FND-VER"].verification_status == "verified"

    clarification = next(
        item for item in result.findings_requiring_clarification if item.finding_id == "FND-LOW"
    )
    assert clarification.question == "Can you confirm the exact window sill height?"
    assert "missing_sill_height" in clarification.reasons
    assert "low_confidence" in clarification.reasons


@pytest.mark.asyncio
async def test_invalid_disagreements_and_recommendations_are_dropped() -> None:
    first = make_finding("FND-1", "privacy", "privacy", ["EV-privacy-001"])
    second = make_finding("FND-2", "privacy", "privacy", ["EV-privacy-002"])
    third = make_finding("FND-3", "daylight", "daylight", ["EV-daylight-001"], severity="high")
    unsupported = make_finding(
        "FND-4",
        "circulation",
        "circulation",
        ["EV-circulation-001"],
        grounding_status="unsupported",
    )
    draft = SynthesisDraft(
        summary="Draft containing invalid disagreements and citations.",
        key_finding_ids=["FND-4", "FND-UNKNOWN"],
        disagreements=[
            DisagreementDraft(
                description="Single-agent conflict should be dropped.",
                finding_ids=["FND-1", "FND-2"],
                evidence_ids=["EV-privacy-001"],
                tradeoff="Same agent only.",
                alternatives=["Option A", "Option B"],
                resolution_status="unresolved",
                resolution_summary="Not a cross-agent conflict.",
            ),
            DisagreementDraft(
                description="Unsupported finding should be dropped.",
                finding_ids=["FND-1", "FND-4"],
                evidence_ids=["EV-privacy-001"],
                tradeoff="Unsupported reference.",
                alternatives=["Option A", "Option B"],
                resolution_status="unresolved",
                resolution_summary="Cannot rely on unsupported finding.",
            ),
            DisagreementDraft(
                description="Uncited evidence ID should be dropped.",
                finding_ids=["FND-1", "FND-3"],
                evidence_ids=["EV-fabricated-999"],
                tradeoff="Fabricated citation.",
                alternatives=["Option A", "Option B"],
                resolution_status="unresolved",
                resolution_summary="Evidence is not cited by participants.",
            ),
        ],
        recommendations=[
            RecommendationDraft(
                title="Fabricated recommendation",
                problem="Uses non-existent evidence.",
                design_consequence="Should be rejected.",
                supporting_evidence=["EV-fabricated-999"],
                severity="low",
                confidence=0.9,
                suggested_next_action="Drop me.",
                requires_human_approval=False,
                finding_ids=["FND-3"],
            ),
            RecommendationDraft(
                title="Severity downgrade attempt",
                problem="Daylight concern on high-severity finding.",
                design_consequence="Cannot downgrade high severity.",
                supporting_evidence=["EV-daylight-001"],
                severity="low",  # must be promoted to high
                confidence=0.7,
                suggested_next_action="Confirm window orientation.",
                requires_human_approval=False,  # must be promoted to True
                finding_ids=["FND-3"],
            ),
        ],
    )
    gateway = FakeGateway(draft)
    agent = ReviewSynthesisAgent(gateway=gateway)  # type: ignore[arg-type]

    result = await agent.synthesize([first, second, third, unsupported], [], [])

    assert result.disagreements == []
    assert result.key_finding_ids == ["FND-3", "FND-1", "FND-2"]
    fnd3_rec = next(rec for rec in result.recommendations if rec.finding_ids == ["FND-3"])
    assert fnd3_rec.title == "Severity downgrade attempt"
    assert fnd3_rec.severity == "high"
    assert fnd3_rec.requires_human_approval is True

"""Unit tests for ReviewSynthesisAgent with mocked LLM responses."""

from __future__ import annotations

from typing import Any

import pytest

from app.agents.llm import LLMUsage, StructuredLLMResult
from app.agents.synthesis import ReviewSynthesisAgent
from app.schemas.findings import AgentFinding, Recommendation
from app.schemas.synthesis import DisagreementDraft, SynthesisDraft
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
    grounding_status: str = "supported",
) -> AgentFinding:
    return AgentFinding(
        id=finding_id,
        agent=agent,
        category=category,
        severity="medium",
        title=f"{agent} finding {finding_id}",
        claim=f"{agent} observed a condition.",
        evidence_ids=evidence_ids,
        recommendation=Recommendation(
            title=f"Review {finding_id}",
            description="Review the cited evidence.",
            evidence_ids=evidence_ids,
        ),
        confidence=0.8,
        requires_human_approval=False,
        finding_type="potential_risk",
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
async def test_no_supported_findings_skips_llm_call() -> None:
    gateway = FakeGateway(SynthesisDraft(summary="should not be called"))
    agent = ReviewSynthesisAgent(gateway=gateway)  # type: ignore[arg-type]

    result = await agent.synthesize(
        [
            make_finding(
                "FND-1",
                "daylight",
                "daylight",
                ["EV-daylight-001"],
                grounding_status="unsupported",
            )
        ],
        [make_uncertainty()],
        [],
    )

    assert gateway.calls == []
    assert result.summary == "No supported specialist findings were produced."
    assert result.key_finding_ids == []
    assert result.disagreements == []


@pytest.mark.asyncio
async def test_no_supported_findings_mentions_agent_errors() -> None:
    gateway = FakeGateway(SynthesisDraft(summary="should not be called"))
    agent = ReviewSynthesisAgent(gateway=gateway)  # type: ignore[arg-type]

    result = await agent.synthesize([], [], [{"agent": "daylight", "code": "specialist_failed"}])

    assert gateway.calls == []
    assert "one or more agents failed" in result.summary


@pytest.mark.asyncio
async def test_valid_cross_agent_disagreement_receives_deterministic_id() -> None:
    first = make_finding("FND-1", "privacy", "privacy", ["EV-privacy-001"])
    second = make_finding("FND-2", "daylight", "daylight", ["EV-daylight-001"])
    draft = SynthesisDraft(
        summary="Two specialists identify a genuine tradeoff.",
        key_finding_ids=["FND-1", "FND-2", "FND-1", "FND-UNKNOWN"],
        disagreements=[
            DisagreementDraft(
                description="Screening improves privacy but reduces daylight.",
                finding_ids=["FND-1", "FND-2"],
                evidence_ids=["EV-privacy-001", "EV-daylight-001"],
                tradeoff="Privacy versus natural light.",
                alternatives=["Add translucent screen", "Keep glazing open"],
                resolution_status="tradeoff_identified",
                resolution_summary="Present options for client selection.",
            )
        ],
    )
    gateway = FakeGateway(draft)
    agent = ReviewSynthesisAgent(gateway=gateway)  # type: ignore[arg-type]

    result_one = await agent.synthesize([first, second], [], [])
    result_two = await agent.synthesize([first, second], [], [])

    assert len(gateway.calls) == 2
    assert gateway.calls[0]["operation"] == "review_synthesis"
    assert result_one.key_finding_ids == ["FND-1", "FND-2"]
    assert len(result_one.disagreements) == 1
    assert result_one.disagreements[0].id.startswith("DIS-")
    assert result_one.disagreements[0].id == result_two.disagreements[0].id


@pytest.mark.asyncio
async def test_invalid_disagreements_are_dropped_and_key_ids_fall_back() -> None:
    first = make_finding("FND-1", "privacy", "privacy", ["EV-privacy-001"])
    second = make_finding("FND-2", "privacy", "privacy", ["EV-privacy-002"])
    third = make_finding("FND-3", "daylight", "daylight", ["EV-daylight-001"])
    unsupported = make_finding(
        "FND-4",
        "circulation",
        "circulation",
        ["EV-circulation-001"],
        grounding_status="unsupported",
    )
    draft = SynthesisDraft(
        summary="Draft containing invalid disagreements.",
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
                description="Unknown/unsupported finding should be dropped.",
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
    )
    gateway = FakeGateway(draft)
    agent = ReviewSynthesisAgent(gateway=gateway)  # type: ignore[arg-type]

    result = await agent.synthesize([first, second, third, unsupported], [], [])

    assert result.disagreements == []
    assert result.key_finding_ids == ["FND-1", "FND-2", "FND-3"]

"""Coordinator agent that synthesizes independent specialist findings."""

from __future__ import annotations

import hashlib
from typing import Any

import structlog
from langchain_core.messages import HumanMessage, SystemMessage

from app.agents.llm import LLMGateway
from app.agents.prompts.synthesis import SYNTHESIS_PROMPT_VERSION, build_synthesis_prompt
from app.schemas.findings import AgentFinding
from app.schemas.synthesis import (
    AgentDisagreement,
    DisagreementDraft,
    ReviewSynthesis,
    SynthesisDraft,
)
from app.schemas.uncertainty import Uncertainty

logger = structlog.get_logger(__name__)


class ReviewSynthesisAgent:
    """Combine specialist outputs while preserving their evidence and disagreements."""

    def __init__(self, gateway: LLMGateway | None = None) -> None:
        self._gateway = gateway or LLMGateway()

    async def synthesize(
        self,
        findings: list[AgentFinding],
        uncertainties: list[Uncertainty],
        agent_errors: list[dict[str, Any]],
    ) -> ReviewSynthesis:
        """Produce a concise summary and validate every cross-agent reference."""
        supported = [finding for finding in findings if finding.grounding_status == "supported"]
        if not supported:
            summary = (
                "No supported specialist findings were produced."
                if not agent_errors
                else "No supported specialist findings were produced; one or more agents failed."
            )
            return ReviewSynthesis(summary=summary)

        system_prompt, user_prompt = build_synthesis_prompt(
            findings=[finding.model_dump(mode="json") for finding in findings],
            uncertainties=[item.model_dump(mode="json") for item in uncertainties],
            agent_errors=agent_errors,
        )
        result = await self._gateway.structured(
            output_schema=SynthesisDraft,
            messages=[
                SystemMessage(content=system_prompt),
                HumanMessage(content=user_prompt),
            ],
            operation="review_synthesis",
        )
        by_id = {finding.id: finding for finding in supported}
        key_ids = _unique_known(result.output.key_finding_ids, set(by_id))
        if not key_ids:
            key_ids = list(by_id)
        disagreements = [
            validated
            for item in result.output.disagreements
            if (validated := _validate_disagreement(item, by_id)) is not None
        ]
        synthesis = ReviewSynthesis(
            summary=result.output.summary,
            key_finding_ids=key_ids,
            disagreements=disagreements,
        )
        logger.info(
            "review_synthesis_completed",
            prompt_version=SYNTHESIS_PROMPT_VERSION,
            model=result.usage.model,
            attempts=result.attempts,
            repaired=result.repaired,
            total_tokens=result.usage.total_tokens,
            finding_count=len(findings),
            disagreement_count=len(disagreements),
        )
        return synthesis


def _unique_known(values: list[str], known: set[str]) -> list[str]:
    """Keep known identifiers once, preserving order."""
    seen: set[str] = set()
    unique: list[str] = []
    for value in values:
        if value in known and value not in seen:
            seen.add(value)
            unique.append(value)
    return unique


def _validate_disagreement(
    disagreement: DisagreementDraft,
    findings: dict[str, AgentFinding],
) -> AgentDisagreement | None:
    """Reject cross-agent claims not supported by their findings and citations."""
    participants = [findings.get(item) for item in disagreement.finding_ids]
    if any(item is None for item in participants):
        logger.warning(
            "review_synthesis_disagreement_dropped",
            reason="unknown_finding_id",
        )
        return None
    valid_participants = [item for item in participants if item is not None]
    agents = {item.agent for item in valid_participants}
    if len(agents) < 2:
        logger.warning(
            "review_synthesis_disagreement_dropped",
            reason="single_agent",
        )
        return None

    cited = {evidence_id for item in valid_participants for evidence_id in item.evidence_ids}
    if not set(disagreement.evidence_ids) <= cited:
        logger.warning(
            "review_synthesis_disagreement_dropped",
            reason="unknown_evidence_id",
        )
        return None
    material = "|".join(
        [
            *sorted(disagreement.finding_ids),
            *sorted(disagreement.evidence_ids),
            disagreement.description,
        ]
    )
    identifier = f"DIS-{hashlib.sha256(material.encode('utf-8')).hexdigest()[:12].upper()}"
    return AgentDisagreement(id=identifier, **disagreement.model_dump())

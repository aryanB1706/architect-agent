"""Common specialist agent contract, structured output schema, and grounding wrapper."""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

import structlog
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import Field, FiniteFloat, field_validator, model_validator

from app.agents.llm import LLMGateway
from app.agents.prompts.specialists import build_specialist_prompt
from app.core.config import get_settings
from app.geometry.specialist_evidence import PlanInput, SpecialistEvidenceBundle
from app.schemas.base import Schema
from app.schemas.brief import StructuredBrief
from app.schemas.findings import (
    AgentFinding,
    FindingCategory,
    FindingType,
    Recommendation,
    Severity,
)
from app.schemas.uncertainty import Uncertainty

logger = structlog.get_logger(__name__)


class SpecialistRecommendationDraft(Schema):
    """Recommendation text proposed by a specialist LLM."""

    title: str = Field(min_length=1, max_length=256)
    description: str = Field(min_length=1, max_length=4000)


class SpecialistFindingDraft(Schema):
    """One LLM-proposed specialist finding before deterministic ID and grounding."""

    title: str = Field(min_length=1, max_length=256)
    description: str = Field(min_length=1, max_length=4000)
    severity: Severity
    confidence: FiniteFloat = Field(ge=0, le=1)
    finding_type: FindingType
    evidence_ids: list[str] = Field(min_length=1, max_length=100)
    assumptions: list[str] = Field(default_factory=list, max_length=100)
    recommendation: SpecialistRecommendationDraft
    requires_human_approval: bool

    @field_validator("evidence_ids")
    @classmethod
    def normalize_evidence_ids(cls, values: list[str]) -> list[str]:
        cleaned = _unique_strings(values)
        if not cleaned:
            raise ValueError("at least one evidence id is required")
        return cleaned

    @field_validator("assumptions")
    @classmethod
    def normalize_assumptions(cls, values: list[str]) -> list[str]:
        return _unique_strings(values)

    @model_validator(mode="after")
    def high_severity_requires_approval(self) -> SpecialistFindingDraft:
        if self.severity in {"critical", "high"} and not self.requires_human_approval:
            raise ValueError("critical and high findings require human approval")
        return self


class SpecialistReviewOutput(Schema):
    """Structured output returned by one specialist LLM call."""

    findings: list[SpecialistFindingDraft] = Field(default_factory=list, max_length=50)


class SpecialistAgent(ABC):
    """Base contract for the five independent specialist review agents."""

    agent_name: ClassVar[str]
    category: ClassVar[FindingCategory]
    prompt_version: ClassVar[str]

    def __init__(
        self,
        gateway: LLMGateway | None = None,
        *,
        min_evidence: int | None = None,
    ) -> None:
        self._gateway = gateway or LLMGateway()
        settings = get_settings()
        configured_min = settings.grounding_min_evidence if min_evidence is None else min_evidence
        self._min_evidence = max(1, configured_min)
        self._approval_severities = settings.approval_severities

    @abstractmethod
    def collect_evidence(self, plan: PlanInput) -> SpecialistEvidenceBundle:
        """Collect deterministic category-scoped evidence from the plan."""

    async def review(
        self,
        plan: PlanInput,
        structured_brief: StructuredBrief | Mapping[str, Any] | None = None,
        uncertainties: Sequence[Uncertainty] = (),
    ) -> list[AgentFinding]:
        """Run deterministic evidence collection and return grounded findings."""
        bundle = self.collect_evidence(plan)
        if not bundle.evidence:
            logger.info(
                "specialist_review_skipped",
                agent=self.agent_name,
                category=self.category,
                reason="no_deterministic_evidence",
                warning_count=len(bundle.warnings),
            )
            return []

        system_prompt, user_prompt = build_specialist_prompt(
            self.category,
            structured_brief=_brief_payload(structured_brief),
            uncertainties=[item.model_dump(mode="json") for item in uncertainties],
            evidence=bundle.evidence,
            context=bundle.context,
            warnings=bundle.warnings,
        )
        result = await self._gateway.structured(
            output_schema=SpecialistReviewOutput,
            messages=[
                SystemMessage(content=system_prompt),
                HumanMessage(content=user_prompt),
            ],
            operation=f"{self.agent_name}_review",
        )
        findings = self._finalize_findings(bundle, result.output.findings)
        logger.info(
            "specialist_review_completed",
            agent=self.agent_name,
            category=self.category,
            prompt_version=self.prompt_version,
            evidence_count=len(bundle.evidence),
            finding_count=len(findings),
            unsupported_count=sum(
                1 for finding in findings if finding.grounding_status == "unsupported"
            ),
            model=result.usage.model,
            attempts=result.attempts,
            repaired=result.repaired,
            total_tokens=result.usage.total_tokens,
        )
        return findings

    async def analyze(
        self,
        plan: PlanInput,
        structured_brief: StructuredBrief | Mapping[str, Any] | None = None,
        uncertainties: Sequence[Uncertainty] = (),
    ) -> list[AgentFinding]:
        """Alias for ``review`` to match other agent entry points."""
        return await self.review(
            plan,
            structured_brief=structured_brief,
            uncertainties=uncertainties,
        )

    def _finalize_findings(
        self,
        bundle: SpecialistEvidenceBundle,
        drafts: Sequence[SpecialistFindingDraft],
    ) -> list[AgentFinding]:
        """Assign IDs, validate citations, and enforce deterministic safety rules."""
        valid_evidence_ids = {item.id for item in bundle.evidence if item.category == self.category}
        occurrences: dict[str, int] = {}
        findings: list[AgentFinding] = []

        for draft in drafts:
            finding_id = _build_finding_id(
                bundle.plan_hash,
                self.agent_name,
                self.category,
                draft,
                occurrences,
            )
            citations = _unique_strings(draft.evidence_ids)
            valid_citations = [
                evidence_id for evidence_id in citations if evidence_id in valid_evidence_ids
            ]
            is_supported = len(valid_citations) >= self._min_evidence and len(
                valid_citations
            ) == len(citations)
            if not is_supported:
                logger.warning(
                    "specialist_finding_grounding_failed",
                    agent=self.agent_name,
                    category=self.category,
                    finding_id=finding_id,
                    cited_count=len(citations),
                    valid_cited_count=len(valid_citations),
                    min_evidence=self._min_evidence,
                )

            assumptions = [_label_assumption(item) for item in draft.assumptions]
            if not is_supported:
                assumptions = _unique_strings(
                    [
                        *assumptions,
                        "Assumption: Evidence citations could not be fully verified; this "
                        "finding is marked unsupported and cannot support approved "
                        "recommendations.",
                    ]
                )

            finding_type: FindingType = draft.finding_type if is_supported else "potential_risk"
            requires_approval = (
                draft.requires_human_approval or draft.severity in self._approval_severities
            )
            findings.append(
                AgentFinding(
                    id=finding_id,
                    agent=self.agent_name,
                    category=self.category,
                    severity=draft.severity,
                    title=draft.title,
                    claim=draft.description,
                    evidence_ids=citations,
                    recommendation=Recommendation(
                        title=draft.recommendation.title,
                        description=draft.recommendation.description,
                        evidence_ids=citations,
                    ),
                    confidence=draft.confidence,
                    requires_human_approval=requires_approval,
                    assumptions=assumptions,
                    finding_type=finding_type,
                    grounding_status="supported" if is_supported else "unsupported",
                )
            )
        return findings


def _brief_payload(
    structured_brief: StructuredBrief | Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Normalize a structured brief or mapping into a JSON-ready prompt payload."""
    if structured_brief is None:
        return None
    if isinstance(structured_brief, StructuredBrief):
        return structured_brief.model_dump(mode="json")
    return dict(structured_brief)


def _build_finding_id(
    plan_hash: str,
    agent_name: str,
    category: FindingCategory,
    draft: SpecialistFindingDraft,
    occurrences: dict[str, int],
) -> str:
    """Return a deterministic, plan-scoped finding identifier."""
    plan_tag = plan_hash.removeprefix("sha256:")[:8].upper()
    payload = json.dumps(
        {
            "agent": agent_name,
            "category": category,
            "title": draft.title,
            "description": draft.description,
            "evidence_ids": draft.evidence_ids,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:8].upper()
    base_id = f"FND-{category.upper()}-{plan_tag}-{digest}"
    occurrence = occurrences.get(base_id, 0) + 1
    occurrences[base_id] = occurrence
    return base_id if occurrence == 1 else f"{base_id}-{occurrence}"


def _label_assumption(value: str) -> str:
    """Ensure every supplied assumption is visibly labelled."""
    stripped = value.strip()
    if stripped.lower().startswith(("assumption:", "assumed:")):
        return stripped
    return f"Assumption: {stripped}"


def _unique_strings(values: Sequence[str]) -> list[str]:
    """Strip, drop empty strings, and de-duplicate while preserving order."""
    seen: set[str] = set()
    unique: list[str] = []
    for value in values:
        stripped = value.strip()
        if not stripped or stripped in seen:
            continue
        seen.add(stripped)
        unique.append(stripped)
    return unique

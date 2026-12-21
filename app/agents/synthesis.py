"""Synthesis agent combining independent specialist outputs with policy guards."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from collections.abc import Sequence
from itertools import combinations
from typing import Any

import structlog
from langchain_core.messages import HumanMessage, SystemMessage

from app.agents.llm import LLMGateway
from app.agents.prompts.synthesis import SYNTHESIS_PROMPT_VERSION, build_synthesis_prompt
from app.core.config import get_settings
from app.schemas.findings import AgentFinding, Severity
from app.schemas.synthesis import (
    AgentDisagreement,
    ClarificationItem,
    ClarificationItemDraft,
    DisagreementDraft,
    DuplicateFindingGroup,
    DuplicateGroupDraft,
    RecommendationDraft,
    RecommendationVerificationStatus,
    ReviewSynthesis,
    SynthesisDraft,
    SynthesizedRecommendation,
)
from app.schemas.uncertainty import Uncertainty

logger = structlog.get_logger(__name__)

DEFAULT_LOW_CONFIDENCE_THRESHOLD = 0.6

_SEVERITY_RANK: dict[Severity, int] = {
    "critical": 0,
    "high": 1,
    "medium": 2,
    "low": 3,
}

_WHITESPACE_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^a-z0-9\s]")


class ReviewSynthesisAgent:
    """Combine specialist findings while preserving conflicts, duplicates, and uncertainty."""

    def __init__(
        self,
        gateway: LLMGateway | None = None,
        *,
        low_confidence_threshold: float = DEFAULT_LOW_CONFIDENCE_THRESHOLD,
        approval_severities: set[str] | None = None,
    ) -> None:
        if not 0.0 <= low_confidence_threshold <= 1.0:
            raise ValueError("low_confidence_threshold must be between 0 and 1")
        self._gateway = gateway or LLMGateway()
        self._low_confidence_threshold = low_confidence_threshold
        self._approval_severities = (
            set(approval_severities)
            if approval_severities is not None
            else get_settings().approval_severities
        )

    async def synthesize(
        self,
        findings: Sequence[AgentFinding],
        uncertainties: Sequence[Uncertainty],
        agent_errors: Sequence[dict[str, Any]],
    ) -> ReviewSynthesis:
        """Synthesize specialist outputs with deterministic grounding and safety checks."""
        combined = _combine_and_prioritize(findings)
        prioritized_ids = [finding.id for finding in combined]
        low_confidence_ids = [
            finding.id
            for finding in combined
            if finding.confidence < self._low_confidence_threshold
        ]
        verified_ids = [
            finding.id
            for finding in combined
            if (
                finding.grounding_status == "supported"
                and finding.finding_type == "verified"
                and finding.confidence >= self._low_confidence_threshold
            )
        ]

        supported = [finding for finding in combined if finding.grounding_status == "supported"]
        if not supported:
            clarifications = _build_clarifications(
                combined=combined,
                llm_clarifications=(),
                escalated_finding_ids=set(),
                low_confidence_ids=set(low_confidence_ids),
            )
            summary = (
                "No supported specialist findings were produced."
                if not agent_errors
                else "No supported specialist findings were produced; one or more agents failed."
            )
            return ReviewSynthesis(
                summary=summary,
                combined_findings=combined,
                prioritized_finding_ids=prioritized_ids,
                verified_finding_ids=[],
                low_confidence_finding_ids=low_confidence_ids,
                findings_requiring_clarification=clarifications,
            )

        system_prompt, user_prompt = build_synthesis_prompt(
            findings=[finding.model_dump(mode="json") for finding in combined],
            uncertainties=[item.model_dump(mode="json") for item in uncertainties],
            agent_errors=list(agent_errors),
            low_confidence_threshold=self._low_confidence_threshold,
        )
        result = await self._gateway.structured(
            output_schema=SynthesisDraft,
            messages=[
                SystemMessage(content=system_prompt),
                HumanMessage(content=user_prompt),
            ],
            operation="review_synthesis",
        )

        by_id = {finding.id: finding for finding in combined}
        supported_by_id = {finding.id: finding for finding in supported}

        disagreements = [
            validated
            for item in result.output.disagreements
            if (validated := _validate_disagreement(item, supported_by_id)) is not None
        ]
        conflict_pairs = _collect_conflict_pairs(disagreements)
        escalated_conflict_ids = [item.id for item in disagreements if item.escalated]
        escalated_finding_ids = {
            finding_id
            for item in disagreements
            if item.escalated
            for finding_id in item.finding_ids
        }

        duplicate_groups = _build_duplicate_groups(
            combined=combined,
            supported=supported,
            llm_groups=result.output.duplicate_groups,
            by_id=by_id,
            conflict_pairs=conflict_pairs,
        )

        low_confidence_set = set(low_confidence_ids)
        recommendations = _build_recommendations(
            supported=supported,
            supported_by_id=supported_by_id,
            llm_recommendations=result.output.recommendations,
            duplicate_groups=duplicate_groups,
            escalated_finding_ids=escalated_finding_ids,
            low_confidence_ids=low_confidence_set,
            approval_severities=self._approval_severities,
        )

        clarifications = _build_clarifications(
            combined=combined,
            llm_clarifications=result.output.clarifications,
            escalated_finding_ids=escalated_finding_ids,
            low_confidence_ids=low_confidence_set,
        )

        key_ids = _unique_known(result.output.key_finding_ids, set(supported_by_id))
        if not key_ids:
            key_ids = [finding.id for finding in supported]
        # Never omit either side of a retained disagreement from key_finding_ids.
        conflict_finding_ids = [
            finding_id for item in disagreements for finding_id in item.finding_ids
        ]
        key_ids = _unique_known([*key_ids, *conflict_finding_ids], set(supported_by_id))

        synthesis = ReviewSynthesis(
            summary=result.output.summary,
            key_finding_ids=key_ids,
            combined_findings=combined,
            prioritized_finding_ids=prioritized_ids,
            verified_finding_ids=verified_ids,
            low_confidence_finding_ids=low_confidence_ids,
            duplicate_groups=duplicate_groups,
            disagreements=disagreements,
            escalated_conflict_ids=escalated_conflict_ids,
            recommendations=recommendations,
            findings_requiring_clarification=clarifications,
        )
        logger.info(
            "review_synthesis_completed",
            prompt_version=SYNTHESIS_PROMPT_VERSION,
            model=result.usage.model,
            attempts=result.attempts,
            repaired=result.repaired,
            total_tokens=result.usage.total_tokens,
            finding_count=len(combined),
            duplicate_group_count=len(duplicate_groups),
            disagreement_count=len(disagreements),
            escalated_conflict_count=len(escalated_conflict_ids),
            recommendation_count=len(recommendations),
            clarification_count=len(clarifications),
            low_confidence_count=len(low_confidence_ids),
        )
        return synthesis


def _combine_and_prioritize(findings: Sequence[AgentFinding]) -> list[AgentFinding]:
    """Deduplicate strictly by exact finding ID and sort by severity priority."""
    seen: set[str] = set()
    unique: list[AgentFinding] = []
    for finding in findings:
        if finding.id not in seen:
            seen.add(finding.id)
            unique.append(finding)
    return sorted(unique, key=_priority_key)


def _priority_key(finding: AgentFinding) -> tuple[int, int, float, str]:
    """Sort critical -> low, supported -> unsupported, higher confidence first."""
    return (
        _SEVERITY_RANK[finding.severity],
        0 if finding.grounding_status == "supported" else 1,
        -float(finding.confidence),
        finding.id,
    )


def _unique_known(values: Sequence[str], known: set[str]) -> list[str]:
    """Keep known identifiers once, preserving order."""
    seen: set[str] = set()
    unique: list[str] = []
    for value in values:
        if value in known and value not in seen:
            seen.add(value)
            unique.append(value)
    return unique


def _stable_id(prefix: str, parts: Sequence[str]) -> str:
    """Create a deterministic identifier from canonical string parts."""
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:12].upper()
    return f"{prefix}-{digest}"


def _normalize_text(text: str) -> str:
    """Normalize text for deterministic duplicate comparison."""
    lowered = _PUNCT_RE.sub(" ", text.lower())
    return _WHITESPACE_RE.sub(" ", lowered).strip()


def _collect_conflict_pairs(
    disagreements: Sequence[AgentDisagreement],
) -> set[tuple[str, str]]:
    """Return every unordered pair of finding IDs linked by a disagreement."""
    pairs: set[tuple[str, str]] = set()
    for disagreement in disagreements:
        for left, right in combinations(sorted(disagreement.finding_ids), 2):
            pairs.add((left, right))
    return pairs


def _group_conflicts_with_disagreement(
    finding_ids: Sequence[str],
    conflict_pairs: set[tuple[str, str]],
) -> bool:
    return any(
        (left, right) in conflict_pairs for left, right in combinations(sorted(finding_ids), 2)
    )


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

    payload = disagreement.model_dump()
    if not payload["evidence_explanation"]:
        payload["evidence_explanation"] = (
            f"Based on cited evidence ({', '.join(disagreement.evidence_ids)}): "
            f"{disagreement.resolution_summary}"
        )

    escalated = disagreement.resolution_status == "unresolved"
    escalation_reason = (
        "Unresolved cross-agent conflict escalated for human review." if escalated else None
    )
    identifier = _stable_id(
        "DIS",
        [
            *sorted(disagreement.finding_ids),
            *sorted(disagreement.evidence_ids),
            disagreement.description,
        ],
    )
    return AgentDisagreement(
        id=identifier,
        escalated=escalated,
        escalation_reason=escalation_reason,
        **payload,
    )


def _build_duplicate_groups(
    *,
    combined: Sequence[AgentFinding],
    supported: Sequence[AgentFinding],
    llm_groups: Sequence[DuplicateGroupDraft],
    by_id: dict[str, AgentFinding],
    conflict_pairs: set[tuple[str, str]],
) -> list[DuplicateFindingGroup]:
    """Validate LLM duplicate groups and add deterministic matches without merging conflicts."""
    groups: list[DuplicateFindingGroup] = []
    seen_groups: set[tuple[str, ...]] = set()
    grouped_members: set[str] = set()

    for draft in llm_groups:
        if any(finding_id not in by_id for finding_id in draft.finding_ids):
            logger.warning("review_synthesis_duplicate_dropped", reason="unknown_finding_id")
            continue
        if _group_conflicts_with_disagreement(draft.finding_ids, conflict_pairs):
            logger.warning(
                "review_synthesis_duplicate_dropped",
                reason="conflicts_with_disagreement",
            )
            continue

        members = [by_id[finding_id] for finding_id in draft.finding_ids]
        member_evidence_union = {ev for member in members for ev in member.evidence_ids}
        if draft.shared_evidence_ids and not set(draft.shared_evidence_ids) <= (
            member_evidence_union
        ):
            logger.warning("review_synthesis_duplicate_dropped", reason="unknown_evidence_id")
            continue

        shared_evidence = (
            list(draft.shared_evidence_ids)
            if draft.shared_evidence_ids
            else sorted(set.intersection(*(set(member.evidence_ids) for member in members)))
        )
        canonical_id = min(members, key=_priority_key).id
        member_key = tuple(sorted(draft.finding_ids))
        if member_key in seen_groups:
            continue
        seen_groups.add(member_key)
        grouped_members.update(member_key)
        groups.append(
            DuplicateFindingGroup(
                id=_stable_id("DUP", list(member_key)),
                canonical_finding_id=canonical_id,
                finding_ids=sorted(draft.finding_ids),
                shared_evidence_ids=shared_evidence,
                reason=draft.reason,
            )
        )

    # Deterministic supplement: exact normalized title + identical sorted evidence IDs.
    buckets: dict[tuple[tuple[str, ...], str], list[AgentFinding]] = defaultdict(list)
    for finding in supported:
        key = (tuple(sorted(set(finding.evidence_ids))), _normalize_text(finding.title))
        buckets[key].append(finding)

    for (evidence_key, _normalized_title), bucket in buckets.items():
        if len(bucket) < 2:
            continue
        candidate_ids = [finding.id for finding in bucket if finding.id not in grouped_members]
        if len(candidate_ids) < 2:
            continue
        if _group_conflicts_with_disagreement(candidate_ids, conflict_pairs):
            logger.warning(
                "review_synthesis_duplicate_dropped",
                reason="conflicts_with_disagreement",
            )
            continue
        ordered_candidates = sorted(
            (by_id[finding_id] for finding_id in candidate_ids),
            key=_priority_key,
        )
        member_ids = sorted(candidate_ids)
        member_key = tuple(member_ids)
        if member_key in seen_groups:
            continue
        seen_groups.add(member_key)
        grouped_members.update(member_key)
        groups.append(
            DuplicateFindingGroup(
                id=_stable_id("DUP", list(member_key)),
                canonical_finding_id=ordered_candidates[0].id,
                finding_ids=member_ids,
                shared_evidence_ids=list(evidence_key),
                reason="Findings share identical evidence IDs and normalized title.",
            )
        )

    # Keep duplicate group order aligned with combined finding priority.
    priority_index = {finding.id: idx for idx, finding in enumerate(combined)}
    return sorted(groups, key=lambda group: priority_index[group.canonical_finding_id])


def _enforce_verification_status(
    *,
    requested: RecommendationVerificationStatus,
    members: Sequence[AgentFinding],
    escalated_conflict: bool,
    low_confidence_ids: set[str],
) -> RecommendationVerificationStatus:
    """Never treat low-confidence, assumption-based, or conflicted findings as verified."""
    has_low_confidence = any(member.id in low_confidence_ids for member in members)
    has_unsupported = any(member.grounding_status != "supported" for member in members)
    has_assumptions = any(bool(member.assumptions) for member in members)
    all_verified_type = all(member.finding_type == "verified" for member in members)

    if escalated_conflict or has_low_confidence or has_unsupported:
        return "needs_clarification"
    if not all_verified_type or has_assumptions:
        return "needs_clarification" if requested == "needs_clarification" else "potential_risk"
    return requested


def _highest_severity(members: Sequence[AgentFinding]) -> Severity:
    return min((member.severity for member in members), key=lambda item: _SEVERITY_RANK[item])


def _build_recommendations(
    *,
    supported: Sequence[AgentFinding],
    supported_by_id: dict[str, AgentFinding],
    llm_recommendations: Sequence[RecommendationDraft],
    duplicate_groups: Sequence[DuplicateFindingGroup],
    escalated_finding_ids: set[str],
    low_confidence_ids: set[str],
    approval_severities: set[str],
) -> list[SynthesizedRecommendation]:
    """Validate LLM recommendations and fill gaps deterministically without dropping conflicts."""
    recommendations: list[SynthesizedRecommendation] = []
    covered_ids: set[str] = set()

    non_canonical_duplicates: set[str] = set()
    for group in duplicate_groups:
        for member_id in group.finding_ids:
            # Never hide a finding that participates in an escalated conflict.
            if member_id != group.canonical_finding_id and member_id not in escalated_finding_ids:
                non_canonical_duplicates.add(member_id)

    for draft in llm_recommendations:
        valid_ids = _unique_known(draft.finding_ids, set(supported_by_id))
        if not valid_ids:
            logger.warning("review_synthesis_recommendation_dropped", reason="unknown_finding_id")
            continue
        members = [supported_by_id[finding_id] for finding_id in valid_ids]
        allowed_evidence = {ev for member in members for ev in member.evidence_ids}
        if not set(draft.supporting_evidence) <= allowed_evidence:
            logger.warning("review_synthesis_recommendation_dropped", reason="unknown_evidence_id")
            continue

        severity = min(
            [draft.severity, _highest_severity(members)],
            key=lambda item: _SEVERITY_RANK[item],
        )
        confidence = min(float(draft.confidence), *(float(member.confidence) for member in members))
        escalated_conflict = any(member.id in escalated_finding_ids for member in members)
        requires_approval = (
            draft.requires_human_approval
            or severity in approval_severities
            or escalated_conflict
            or any(member.requires_human_approval for member in members)
        )
        verification_status = _enforce_verification_status(
            requested=draft.verification_status,
            members=members,
            escalated_conflict=escalated_conflict,
            low_confidence_ids=low_confidence_ids,
        )
        rec_id = _stable_id("REC", [*sorted(valid_ids), draft.title])
        recommendations.append(
            SynthesizedRecommendation(
                id=rec_id,
                title=draft.title,
                problem=draft.problem,
                design_consequence=draft.design_consequence,
                supporting_evidence=list(draft.supporting_evidence),
                severity=severity,
                confidence=confidence,
                suggested_next_action=draft.suggested_next_action,
                requires_human_approval=requires_approval,
                finding_ids=valid_ids,
                verification_status=verification_status,
                escalated_conflict=escalated_conflict,
            )
        )
        covered_ids.update(valid_ids)

    # Deterministic fallback ensures every supported non-duplicate (and conflicted) finding
    # yields a complete recommendation with all mandatory fields.
    for finding in supported:
        if finding.id in covered_ids or finding.id in non_canonical_duplicates:
            continue
        escalated_conflict = finding.id in escalated_finding_ids
        requires_approval = (
            finding.requires_human_approval
            or finding.severity in approval_severities
            or escalated_conflict
        )
        verification_status = _enforce_verification_status(
            requested="verified" if finding.finding_type == "verified" else "potential_risk",
            members=[finding],
            escalated_conflict=escalated_conflict,
            low_confidence_ids=low_confidence_ids,
        )
        consequence = (
            finding.assumptions[0]
            if finding.assumptions
            else (
                f"Potential {finding.category.replace('_', ' ')} impact "
                f"({finding.severity} severity) based on cited evidence."
            )
        )
        recommendations.append(
            SynthesizedRecommendation(
                id=_stable_id("REC", [finding.id, finding.recommendation.title]),
                title=finding.recommendation.title,
                problem=finding.claim,
                design_consequence=consequence,
                supporting_evidence=list(dict.fromkeys(finding.evidence_ids)),
                severity=finding.severity,
                confidence=finding.confidence,
                suggested_next_action=finding.recommendation.description,
                requires_human_approval=requires_approval,
                finding_ids=[finding.id],
                verification_status=verification_status,
                escalated_conflict=escalated_conflict,
            )
        )

    return sorted(
        recommendations,
        key=lambda rec: (
            _SEVERITY_RANK[rec.severity],
            0 if rec.escalated_conflict else 1,
            -float(rec.confidence),
            rec.id,
        ),
    )


def _build_clarifications(
    *,
    combined: Sequence[AgentFinding],
    llm_clarifications: Sequence[ClarificationItemDraft],
    escalated_finding_ids: set[str],
    low_confidence_ids: set[str],
) -> list[ClarificationItem]:
    """Flag findings needing clarification from deterministic rules and validated LLM notes."""
    by_id = {finding.id: finding for finding in combined}
    reasons_by_id: dict[str, list[str]] = defaultdict(list)
    question_by_id: dict[str, str] = {}

    for draft in llm_clarifications:
        if draft.finding_id not in by_id:
            continue
        reasons_by_id[draft.finding_id].extend(draft.reasons)
        question_by_id[draft.finding_id] = draft.question

    for finding in combined:
        if finding.id in low_confidence_ids:
            reasons_by_id[finding.id].append("low_confidence")
        if finding.grounding_status == "unsupported":
            reasons_by_id[finding.id].append("unsupported_evidence")
        if finding.assumptions:
            reasons_by_id[finding.id].append("contains_assumptions")
        if finding.id in escalated_finding_ids:
            reasons_by_id[finding.id].append("unresolved_conflict")

    items: list[ClarificationItem] = []
    for finding in combined:
        reasons = list(dict.fromkeys(reasons_by_id.get(finding.id, ())))
        if not reasons:
            continue
        question = question_by_id.get(finding.id) or _default_clarification_question(
            finding, reasons
        )
        items.append(
            ClarificationItem(
                id=_stable_id("CLR", [finding.id, *sorted(reasons)]),
                finding_id=finding.id,
                reasons=reasons,
                question=question,
                severity=finding.severity,
                confidence=finding.confidence,
                evidence_ids=list(dict.fromkeys(finding.evidence_ids)),
            )
        )

    return sorted(
        items,
        key=lambda item: (_SEVERITY_RANK[item.severity], float(item.confidence), item.finding_id),
    )


def _default_clarification_question(finding: AgentFinding, reasons: Sequence[str]) -> str:
    """Create a grounded fallback clarification question without inventing details."""
    reason_text = ", ".join(reason.replace("_", " ") for reason in reasons)
    return (
        f"Please clarify the design intent or missing evidence for '{finding.title}' "
        f"(flagged for: {reason_text})."
    )

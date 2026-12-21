"""Brief Analyst Agent: converts unstructured briefs into validated structured briefs."""

from __future__ import annotations

from collections.abc import Iterable

import structlog
from langchain_core.messages import HumanMessage, SystemMessage

from app.agents.llm import LLMGateway
from app.agents.prompts.brief_extraction import (
    BRIEF_EXTRACTION_PROMPT_VERSION,
    build_brief_extraction_prompt,
)
from app.schemas.brief import (
    UNKNOWN,
    BriefExtraction,
    FurnitureRequirement,
    RoomRequirement,
    StructuredBrief,
)
from app.schemas.plan import ClientBrief

logger = structlog.get_logger(__name__)

_REQUIRED_CATEGORIES: tuple[str, ...] = (
    "required_rooms",
    "client_preferences",
    "functional_requirements",
    "apartment_constraints",
    "furniture_requirements",
    "success_criteria",
)


class BriefAnalystAgent:
    """Extract requirements from a client brief without inventing missing details."""

    def __init__(self, gateway: LLMGateway | None = None) -> None:
        self._gateway = gateway or LLMGateway()

    async def analyze(self, brief: ClientBrief | str) -> StructuredBrief:
        """Return a validated structured brief that preserves the original brief text."""
        client_brief = brief if isinstance(brief, ClientBrief) else ClientBrief(text=brief)
        system_prompt, user_prompt = build_brief_extraction_prompt(
            client_brief.text,
            goals=client_brief.goals,
            assumptions=client_brief.assumptions,
        )
        result = await self._gateway.structured(
            output_schema=BriefExtraction,
            messages=[
                SystemMessage(content=system_prompt),
                HumanMessage(content=user_prompt),
            ],
            operation="brief_extraction",
        )
        structured = _compose_structured_brief(client_brief.text, result.output)
        logger.info(
            "brief_analysis_completed",
            prompt_version=BRIEF_EXTRACTION_PROMPT_VERSION,
            model=result.usage.model,
            attempts=result.attempts,
            repaired=result.repaired,
            total_tokens=result.usage.total_tokens,
        )
        return structured


def _compose_structured_brief(
    original_brief: str,
    extraction: BriefExtraction,
) -> StructuredBrief:
    """Attach the untouched brief and mark any missing extraction category as unknown."""
    room_unknowns: list[str] = []
    rooms: list[RoomRequirement] = []
    for room in extraction.required_rooms:
        purpose = _normalize_unknown(room.purpose)
        if purpose == UNKNOWN:
            room_unknowns.append(f"room purpose for {room.name}: {UNKNOWN}")
        rooms.append(
            room.model_copy(
                update={
                    "purpose": purpose,
                    "source_references": _unique_strings(room.source_references),
                }
            )
        )

    furniture: list[FurnitureRequirement] = []
    for item in extraction.furniture_requirements:
        furniture.append(
            item.model_copy(
                update={
                    "room": _normalize_unknown(item.room),
                    "requirements": _unique_strings(item.requirements),
                    "source_references": _unique_strings(item.source_references),
                }
            )
        )

    client_preferences = _unique_strings(extraction.client_preferences)
    functional_requirements = _unique_strings(extraction.functional_requirements)
    apartment_constraints = _unique_strings(extraction.apartment_constraints)
    success_criteria = _unique_strings(extraction.success_criteria)
    assumptions = _unique_strings(extraction.assumptions)
    unknowns = _unique_strings([*extraction.unknowns, *room_unknowns])

    present = {
        "required_rooms": rooms,
        "client_preferences": client_preferences,
        "functional_requirements": functional_requirements,
        "apartment_constraints": apartment_constraints,
        "furniture_requirements": furniture,
        "success_criteria": success_criteria,
    }
    for category in _REQUIRED_CATEGORIES:
        if not present[category]:
            marker = f"{category}: {UNKNOWN}"
            if marker not in unknowns:
                unknowns.append(marker)

    return StructuredBrief(
        original_brief=original_brief,
        required_rooms=rooms,
        client_preferences=client_preferences,
        functional_requirements=functional_requirements,
        apartment_constraints=apartment_constraints,
        furniture_requirements=furniture,
        success_criteria=success_criteria,
        assumptions=assumptions,
        unknowns=unknowns,
        source_references=_unique_strings(extraction.source_references),
    )


def _normalize_unknown(value: str) -> str:
    """Return the canonical unknown marker for blank or case-variant values."""
    stripped = value.strip()
    if not stripped or stripped.lower() == UNKNOWN:
        return UNKNOWN
    return stripped


def _unique_strings(values: Iterable[str]) -> list[str]:
    """Strip, drop empty strings, and de-duplicate while preserving order."""
    seen: set[str] = set()
    cleaned: list[str] = []
    for value in values:
        stripped = value.strip()
        if not stripped or stripped in seen:
            continue
        seen.add(stripped)
        cleaned.append(stripped)
    return cleaned

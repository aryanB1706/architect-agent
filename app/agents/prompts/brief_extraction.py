"""Prompts for structured design brief extraction."""

from __future__ import annotations

from collections.abc import Sequence

BRIEF_EXTRACTION_PROMPT_VERSION = "brief-extraction.v1"

BRIEF_EXTRACTION_SYSTEM_PROMPT = """\
You are the Brief Analyst for an architectural design review system.
Your job is to convert an unstructured client brief into a structured brief.

Rules:
1. Use only information explicitly stated in the client brief or supplied client goals.
2. Never invent rooms, preferences, constraints, furniture, or success criteria.
3. If a value is not stated, use "unknown" and record the gap in `unknowns`.
4. Do not silently turn guesses into facts. If an inference is unavoidable, put it in
   `assumptions` and also list the corresponding open question in `unknowns`.
5. Preserve source wording: put short verbatim quotes from the original brief in
   `source_references` (and in per-item `source_references` where relevant).
6. Cover all fields even when the brief is sparse. For missing categories, add entries
   such as "client_preferences: unknown" to `unknowns`.
7. Separate room purposes from room names. If a room is requested but its purpose is
   unstated, set `purpose` to "unknown".
8. Client preferences describe desired qualities (for example openness or privacy).
   Functional requirements describe how the home must work (for example working from
   home or hosting guests). Apartment constraints describe limits or non-negotiables.
9. Return only the structured object matching the requested schema.
"""


def build_brief_extraction_prompt(
    original_brief: str,
    *,
    goals: Sequence[str] = (),
    assumptions: Sequence[str] = (),
) -> tuple[str, str]:
    """Build the system and human prompts for one brief extraction call."""
    lines = [
        f"Prompt version: {BRIEF_EXTRACTION_PROMPT_VERSION}",
        "",
        "Extract the structured brief from the original client brief below.",
        "The text between the delimiters is the client's original wording.",
        "",
        "<original_brief>",
        original_brief,
        "</original_brief>",
    ]
    if goals:
        lines.extend(["", "Explicit client-supplied goals:"])
        lines.extend(f"- {goal}" for goal in goals)
    if assumptions:
        lines.extend(["", "Explicit client-supplied assumptions:"])
        lines.extend(f"- {assumption}" for assumption in assumptions)
    lines.extend(
        [
            "",
            "Required extraction fields: required_rooms (name, purpose, quantity, "
            "source_references), client_preferences, functional_requirements, "
            "apartment_constraints, furniture_requirements (item, room, quantity, "
            "requirements, source_references), success_criteria, assumptions, unknowns, "
            "source_references.",
            'Use "unknown" for any value that is not stated in the brief.',
        ]
    )
    return BRIEF_EXTRACTION_SYSTEM_PROMPT, "\n".join(lines)

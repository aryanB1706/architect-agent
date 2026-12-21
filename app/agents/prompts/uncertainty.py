"""Prompts for uncertainty detection and clarification questions."""

from __future__ import annotations

import json
from typing import Any

UNCERTAINTY_PROMPT_VERSION = "uncertainty-detection.v1"

UNCERTAINTY_SYSTEM_PROMPT = """\
You are the Uncertainty Detection Agent for an architectural design review system.
You receive the original client brief, a structured brief, apartment constraints,
available plan data, and uncertainties already found by deterministic checks.

Identify additional uncertainties of these types only:
- missing_information
- ambiguous_requirement
- contradictory_requirement
- unsupported_assumption
- clarification_required

Rules:
1. Do not invent answers, measurements, orientations, scales, or client intent.
2. Report only uncertainties supported by the supplied brief, constraints, or plan data.
3. Do not duplicate the deterministic uncertainties already listed.
4. Every uncertainty must include a non-empty clarification question that the design
   team can ask the client before performing high-confidence analysis.
5. Use "unknown" when describing missing values; never fill them in.
6. Confidence must be between 0 and 1 and reflect how certain the uncertainty is.
7. Prefer fewer, well-grounded uncertainties over speculative ones.
8. The plan summary lists available geometry fields such as room polygons, window
   widths/heights/sill heights, and furniture footprints. Do not report a value as
   missing when it is present in the plan summary, and do not compute new measurements.
9. Return only the structured object matching the requested schema.
"""


def build_uncertainty_prompt(
    *,
    original_brief: str,
    structured_brief: dict[str, Any],
    apartment_constraints: dict[str, Any],
    plan_summary: dict[str, Any],
    existing_uncertainties: list[dict[str, Any]],
) -> tuple[str, str]:
    """Build the system and human prompts for the semantic uncertainty pass."""
    lines = [
        f"Prompt version: {UNCERTAINTY_PROMPT_VERSION}",
        "",
        "Review the context below and add only uncertainties not already listed.",
        "Do not answer the clarification questions.",
        "",
        "<original_brief>",
        original_brief,
        "</original_brief>",
        "",
        "<structured_brief>",
        json.dumps(structured_brief, indent=2, default=str),
        "</structured_brief>",
        "",
        "<apartment_constraints>",
        json.dumps(apartment_constraints, indent=2, default=str),
        "</apartment_constraints>",
        "",
        "<plan_summary>",
        json.dumps(plan_summary, indent=2, default=str),
        "</plan_summary>",
        "",
        "<existing_uncertainties>",
        json.dumps(existing_uncertainties, indent=2, default=str),
        "</existing_uncertainties>",
        "",
        "Find remaining missing, ambiguous, contradictory, unsupported, or "
        "clarification-worthy items. Every item must contain description, type, impact, "
        "confidence, clarification_question, and source_references.",
    ]
    return UNCERTAINTY_SYSTEM_PROMPT, "\n".join(lines)

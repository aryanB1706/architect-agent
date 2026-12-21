"""Furniture Clearance Review Agent: footprints and required clearances."""

from __future__ import annotations

from app.agents.prompts.specialists import FURNITURE_CLEARANCE_PROMPT_VERSION
from app.agents.specialists.base import SpecialistAgent
from app.geometry.specialist_evidence import (
    PlanInput,
    SpecialistEvidenceBundle,
    collect_furniture_clearance_evidence,
)


class FurnitureClearanceReviewAgent(SpecialistAgent):
    """Review deterministic furniture containment and clearance compliance."""

    agent_name = "furniture_clearances"
    category = "furniture_clearances"
    prompt_version = FURNITURE_CLEARANCE_PROMPT_VERSION

    def collect_evidence(self, plan: PlanInput) -> SpecialistEvidenceBundle:
        """Collect deterministic furniture containment and clearance checks."""
        return collect_furniture_clearance_evidence(plan)


FurnitureClearanceAgent = FurnitureClearanceReviewAgent

"""Circulation Review Agent: movement paths, access, and declared openings."""

from __future__ import annotations

from app.agents.prompts.specialists import CIRCULATION_PROMPT_VERSION
from app.agents.specialists.base import SpecialistAgent
from app.geometry.specialist_evidence import (
    PlanInput,
    SpecialistEvidenceBundle,
    collect_circulation_evidence,
)


class CirculationReviewAgent(SpecialistAgent):
    """Review declared door connections, access, and potential bottlenecks."""

    agent_name = "circulation"
    category = "circulation"
    prompt_version = CIRCULATION_PROMPT_VERSION

    def collect_evidence(self, plan: PlanInput) -> SpecialistEvidenceBundle:
        """Collect declared door widths, connection counts, and access context."""
        return collect_circulation_evidence(plan)


CirculationAgent = CirculationReviewAgent

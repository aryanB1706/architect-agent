"""Daylight Review Agent: declared windows, orientation, and proxy limitations."""

from __future__ import annotations

from app.agents.prompts.specialists import DAYLIGHT_PROMPT_VERSION
from app.agents.specialists.base import SpecialistAgent
from app.geometry.specialist_evidence import (
    PlanInput,
    SpecialistEvidenceBundle,
    collect_daylight_evidence,
)


class DaylightReviewAgent(SpecialistAgent):
    """Review declared window information, orientation, and daylight limitations."""

    agent_name = "daylight"
    category = "daylight"
    prompt_version = DAYLIGHT_PROMPT_VERSION

    def collect_evidence(self, plan: PlanInput) -> SpecialistEvidenceBundle:
        """Collect declared windows, orientation, room geometry, and supported ratios."""
        return collect_daylight_evidence(plan)


DaylightAgent = DaylightReviewAgent

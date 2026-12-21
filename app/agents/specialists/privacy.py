"""Privacy Review Agent: private-room relationships and exposure proxies."""

from __future__ import annotations

from app.agents.prompts.specialists import PRIVACY_PROMPT_VERSION
from app.agents.specialists.base import SpecialistAgent
from app.geometry.specialist_evidence import (
    PlanInput,
    SpecialistEvidenceBundle,
    collect_privacy_evidence,
)


class PrivacyReviewAgent(SpecialistAgent):
    """Review room adjacency, direct doors, and declared windows for privacy risk."""

    agent_name = "privacy"
    category = "privacy"
    prompt_version = PRIVACY_PROMPT_VERSION

    def collect_evidence(self, plan: PlanInput) -> SpecialistEvidenceBundle:
        """Collect room adjacency, direct doors, and declared window relationships."""
        return collect_privacy_evidence(plan)


PrivacyAgent = PrivacyReviewAgent

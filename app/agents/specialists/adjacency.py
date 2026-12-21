"""Adjacency Review Agent: required and prohibited room relationships."""

from __future__ import annotations

from app.agents.prompts.specialists import ADJACENCY_PROMPT_VERSION
from app.agents.specialists.base import SpecialistAgent
from app.geometry.specialist_evidence import (
    PlanInput,
    SpecialistEvidenceBundle,
    collect_adjacency_evidence,
)


class AdjacencyReviewAgent(SpecialistAgent):
    """Review shared boundaries, direct doors, and adjacency requirements."""

    agent_name = "adjacency"
    category = "adjacency"
    prompt_version = ADJACENCY_PROMPT_VERSION

    def collect_evidence(self, plan: PlanInput) -> SpecialistEvidenceBundle:
        """Collect adjacency measurements, direct doors, and requirement checks."""
        return collect_adjacency_evidence(plan)


AdjacencyAgent = AdjacencyReviewAgent

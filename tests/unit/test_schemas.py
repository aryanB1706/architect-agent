"""Validation tests for the public review schemas."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.schemas.findings import AgentFinding
from app.schemas.plan import ApartmentPlan


def test_sample_plan_validates() -> None:
    plan_path = Path(__file__).parents[1] / "fixtures" / "sample_plan.json"
    plan = ApartmentPlan.model_validate(json.loads(plan_path.read_text(encoding="utf-8")))

    assert plan.project.units == "mm"
    assert len(plan.levels[0].rooms) == 5


def test_plan_rejects_unknown_geometry_references() -> None:
    invalid_plan = {
        "schema_version": "1.0",
        "project": {"id": "p1", "name": "Apartment"},
        "brief": {"text": "A test plan"},
        "levels": [
            {
                "id": "L1",
                "rooms": [
                    {
                        "id": "room-1",
                        "name": "Living",
                        "type": "living",
                        "polygon": [[0, 0], [1, 0], [1, 1]],
                    }
                ],
                "doors": [
                    {
                        "id": "door-1",
                        "type": "entry",
                        "wall_id": "missing-wall",
                        "position": [0, 0],
                        "width_mm": 800,
                        "connects": ["exterior", "room-1"],
                    }
                ],
            }
        ],
    }

    with pytest.raises(ValidationError, match="unknown wall"):
        ApartmentPlan.model_validate(invalid_plan)


def test_high_severity_finding_requires_human_approval() -> None:
    finding = {
        "id": "finding-1",
        "agent": "daylight",
        "category": "daylight",
        "severity": "high",
        "title": "Low daylight",
        "claim": "The room may not meet the stated daylight goal.",
        "evidence_ids": ["EV-1"],
        "recommendation": {
            "title": "Review window size",
            "description": "Evaluate a larger opening.",
            "evidence_ids": ["EV-1"],
        },
        "confidence": 0.8,
        "requires_human_approval": False,
        "grounding_status": "supported",
    }

    with pytest.raises(ValidationError, match="require human approval"):
        AgentFinding.model_validate(finding)

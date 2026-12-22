"""Deterministic checks for the compact-apartment demo fixture (no LLM calls).

Produces ``docs/demo/deterministic_checks.json``: what the geometry kernel can
establish safely, what it explicitly cannot verify, and which brief constraints are
violated. This complements the live workflow artifact by exposing the measured values
behind the agents' evidence IDs.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.geometry.specialist_evidence import (
    collect_adjacency_evidence,
    collect_daylight_evidence,
    collect_privacy_evidence,
)
from app.geometry.tools import (
    calculate_furniture_clearance,
    calculate_room_area,
    get_room_connections,
    get_window_information,
    validate_plan_geometry,
)
from app.schemas.plan import ApartmentPlan

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = REPO_ROOT / "tests" / "fixtures" / "demo_compact_two_bedroom.json"
OUTPUT_PATH = REPO_ROOT / "docs" / "demo" / "deterministic_checks.json"


def main() -> int:
    """Run the deterministic checks and write the JSON artifact."""
    plan = ApartmentPlan.model_validate(json.loads(FIXTURE_PATH.read_text(encoding="utf-8")))
    validation = validate_plan_geometry(plan)

    room_areas: dict[str, dict[str, Any]] = {}
    for level in plan.levels:
        for room in level.rooms:
            area = calculate_room_area(plan, room.id)
            room_areas[room.id] = {
                "name": room.name,
                "area_sqm": round(area.area.value / 1_000_000, 2) if area.area else None,
            }
    total_area = round(sum(item["area_sqm"] or 0.0 for item in room_areas.values()), 2)

    primary = get_room_connections(plan, "room-primary")
    dining = calculate_furniture_clearance(plan, "furn-dining-table")
    windows = get_window_information(plan)
    adjacency = collect_adjacency_evidence(plan)
    daylight = collect_daylight_evidence(plan)
    privacy = collect_privacy_evidence(plan)

    result: dict[str, Any] = {
        "fixture": str(FIXTURE_PATH.relative_to(REPO_ROOT)),
        "plan_valid": validation.valid,
        "plan_issues": [
            {"severity": issue.severity, "code": issue.code, "message": issue.message}
            for issue in validation.issues
        ],
        "room_areas_sqm": room_areas,
        "total_room_area_sqm": total_area,
        "primary_room_connections": [
            {
                "door_id": connection.door_id,
                "connects": connection.connects,
                "other_space_id": connection.other_space_id,
                "width_mm": connection.width.value,
            }
            for connection in primary.connections
        ],
        "dining_table_clearance": {
            "available_mm": (
                dining.available_clearance.value if dining.available_clearance else None
            ),
            "required_mm": dining.required_clearance.value if dining.required_clearance else None,
            "within_room": dining.within_room,
            "compliance": dining.compliance_status,
            "evidence_ids": [item.id for item in dining.evidence],
        },
        "windows": {
            "north_angle": windows.north_angle.value if windows.north_angle else None,
            "items": [
                {
                    "window_id": window.window_id,
                    "room_id": window.room_id,
                    "width_mm": window.width.value,
                    "height_mm": window.height.value if window.height else None,
                    "sill_height_mm": (window.sill_height.value if window.sill_height else None),
                    "orientation_deg": window.orientation.value,
                    "missing_dimensions": window.missing_dimensions,
                }
                for window in windows.windows
            ],
        },
        "adjacency_requirements": adjacency.context.get("adjacency_requirements", []),
        "daylight_evidence_metrics": sorted({item.metric for item in daylight.evidence}),
        "privacy_context": privacy.context,
    }

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

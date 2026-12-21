"""Unit tests for deterministic geometry tools and LangChain adapters."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.geometry.evidence_builder import compute_plan_hash
from app.geometry.tools import (
    calculate_furniture_clearance,
    calculate_room_area,
    get_adjacent_rooms,
    get_room_connections,
    get_room_dimensions,
    get_window_information,
    validate_plan_geometry,
)
from app.orchestration.geometry_tools import GEOMETRY_TOOL_NAMES, build_geometry_tools
from app.schemas.geometry import (
    AdjacentRoomsResult,
    FurnitureClearanceResult,
    Measurement,
    PlanGeometryValidationResult,
    RoomAreaResult,
    RoomConnectionsResult,
    RoomDimensionsResult,
    WindowInformationResult,
)
from app.schemas.plan import ApartmentPlan

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "sample_plan.json"
EXPECTED_TOOL_NAMES = (
    "get_room_dimensions",
    "calculate_room_area",
    "get_adjacent_rooms",
    "get_room_connections",
    "get_window_information",
    "calculate_furniture_clearance",
    "validate_plan_geometry",
)


def load_sample_plan() -> dict[str, Any]:
    """Load a fresh mutable copy of the canonical sample plan fixture."""
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def level_one(plan: dict[str, Any]) -> dict[str, Any]:
    """Return the first level from a raw plan dictionary."""
    return plan["levels"][0]


def room_by_id(plan: dict[str, Any], room_id: str) -> dict[str, Any]:
    """Find one raw room record by identifier."""
    return next(
        room for level in plan["levels"] for room in level["rooms"] if room["id"] == room_id
    )


def furniture_by_id(plan: dict[str, Any], furniture_id: str) -> dict[str, Any]:
    """Find one raw furniture record by identifier."""
    return next(
        item
        for level in plan["levels"]
        for item in level["furniture"]
        if item["id"] == furniture_id
    )


def door_by_id(plan: dict[str, Any], door_id: str) -> dict[str, Any]:
    """Find one raw door record by identifier."""
    return next(
        door for level in plan["levels"] for door in level["doors"] if door["id"] == door_id
    )


def window_by_id(plan: dict[str, Any], window_id: str) -> dict[str, Any]:
    """Find one raw window record by identifier."""
    return next(
        window
        for level in plan["levels"]
        for window in level["windows"]
        if window["id"] == window_id
    )


def test_room_dimensions_and_area_are_measured_with_explicit_units() -> None:
    plan = load_sample_plan()

    dimensions = get_room_dimensions(plan, "room-living")
    area = calculate_room_area(plan, "room-living")

    assert isinstance(dimensions, RoomDimensionsResult)
    assert dimensions.supported is True
    assert dimensions.calculation.unsupported is False
    assert dimensions.room_name == "Living"
    assert dimensions.room_type == "living"
    assert dimensions.width == Measurement(value=5000, unit="mm", basis="measured")
    assert dimensions.depth == Measurement(value=4200, unit="mm", basis="measured")
    assert dimensions.bounding_box is not None
    assert dimensions.bounding_box.min_x.value == 0
    assert dimensions.bounding_box.max_x.value == 5000
    assert dimensions.bounding_box.min_y.value == 0
    assert dimensions.bounding_box.max_y.value == 4200
    assert {item.metric for item in dimensions.evidence} == {"room_width", "room_depth"}
    assert all(item.unit == "mm" for item in dimensions.evidence)
    assert all(item.category == "geometry" for item in dimensions.evidence)
    assert all(item.provenance.plan_hash.startswith("sha256:") for item in dimensions.evidence)
    assert dimensions.calculation.formula == "width = max_x - min_x; depth = max_y - min_y"

    assert isinstance(area, RoomAreaResult)
    assert area.supported is True
    assert area.calculation.unsupported is False
    assert area.area == Measurement(value=21_000_000, unit="mm^2", basis="measured")
    assert len(area.evidence) == 1
    assert area.evidence[0].metric == "room_area"
    assert area.evidence[0].value == 21_000_000
    assert area.evidence[0].unit == "mm^2"

    parsed_plan = ApartmentPlan.model_validate(plan)
    from_model = get_room_dimensions(parsed_plan, "room-living")
    assert from_model == dimensions
    assert compute_plan_hash(plan) == compute_plan_hash(parsed_plan)


def test_adjacent_rooms_use_same_level_shared_boundaries() -> None:
    plan = load_sample_plan()

    adjacent = get_adjacent_rooms(plan, "room-living")
    lengths = {item.room_id: item.shared_boundary_length.value for item in adjacent.adjacent_rooms}

    assert adjacent.supported is True
    assert lengths == {
        "room-kitchen": 4200,
        "room-primary": 4200,
        "room-bedroom-2": 800,
    }
    assert "room-bath" not in lengths
    assert all(
        item.shared_boundary_length
        == Measurement(
            value=item.shared_boundary_length.value,
            unit="mm",
            basis="measured",
        )
        for item in adjacent.adjacent_rooms
    )
    assert len(adjacent.evidence) == 3
    assert all(item.category == "adjacency" for item in adjacent.evidence)
    assert all(item.unit == "mm" for item in adjacent.evidence)
    assert all("room-living" in item.subject_ids for item in adjacent.evidence)

    kitchen = get_adjacent_rooms(plan, "room-kitchen")
    kitchen_lengths = {
        item.room_id: item.shared_boundary_length.value for item in kitchen.adjacent_rooms
    }
    assert kitchen_lengths == {
        "room-living": 4200,
        "room-bedroom-2": 2200,
        "room-bath": 1800,
    }


def test_room_connections_report_doors_other_spaces_and_widths() -> None:
    plan = load_sample_plan()

    result = get_room_connections(plan, "room-living")
    by_door = {item.door_id: item for item in result.connections}

    assert result.supported is True
    assert result.calculation.unsupported is False
    assert set(by_door) == {
        "door-entry",
        "door-living-kitchen",
        "door-living-primary",
        "door-living-bedroom-2",
    }
    assert by_door["door-entry"].other_space_id == "exterior"
    assert by_door["door-entry"].other_room_name is None
    assert by_door["door-entry"].width == Measurement(value=1000, unit="mm", basis="measured")
    assert by_door["door-living-kitchen"].other_room_name == "Kitchen"
    assert by_door["door-living-kitchen"].width.value == 900
    assert by_door["door-living-primary"].other_room_name == "Primary bedroom"
    assert by_door["door-living-bedroom-2"].width.value == 800
    assert len(result.evidence) == 4
    assert all(item.category == "circulation" for item in result.evidence)
    assert all(item.metric == "door_width" for item in result.evidence)


def test_window_information_reports_declared_windows_without_inventing_data() -> None:
    plan = load_sample_plan()

    living = get_window_information(plan, "room-living")
    all_windows = get_window_information(plan)
    unknown_room = get_window_information(plan, "room-missing")

    assert living.supported is True
    assert living.calculation.unsupported is True
    assert living.room_id == "room-living"
    assert living.north_angle == Measurement(value=0, unit="deg", basis="measured")
    assert len(living.windows) == 1
    window = living.windows[0]
    assert window.window_id == "win-living-south"
    assert window.room_name == "Living"
    assert window.width == Measurement(value=1800, unit="mm", basis="measured")
    assert window.height is None
    assert window.sill_height is None
    assert window.orientation == Measurement(value=180, unit="deg", basis="measured")
    assert window.position.x.value == 2800
    assert window.position.y.value == 0
    assert window.position.x.unit == "mm"
    assert window.missing_dimensions == ["height_mm", "sill_height_mm"]
    assert any("height_mm" in warning for warning in living.warnings)
    assert any("sill_height_mm" in warning for warning in living.warnings)
    assert living.calculation.assumptions == []
    assert {item.metric for item in living.evidence} == {
        "north_angle",
        "window_width",
        "window_orientation",
    }

    assert len(all_windows.windows) == 5
    assert {item.window_id for item in all_windows.windows} == {
        "win-living-south",
        "win-kitchen-south",
        "win-primary-north",
        "win-bedroom-2-north",
        "win-bath-east",
    }
    assert unknown_room.supported is False
    assert unknown_room.calculation.unsupported is True
    assert unknown_room.windows == []
    assert unknown_room.evidence == []


def test_window_information_does_not_assume_north_or_invent_locations() -> None:
    missing_north_plan = load_sample_plan()
    del missing_north_plan["project"]["north_angle_deg"]

    missing_north = get_window_information(missing_north_plan, "room-living")

    assert missing_north.supported is True
    assert missing_north.calculation.unsupported is True
    assert missing_north.north_angle is None
    assert len(missing_north.windows) == 1
    assert missing_north.windows[0].orientation.value == 180
    assert not any(item.metric == "north_angle" for item in missing_north.evidence)
    assert any("north" in warning.lower() for warning in missing_north.warnings)
    assert any("unsupported" in limitation for limitation in missing_north.calculation.limitations)

    no_windows_plan = load_sample_plan()
    level_one(no_windows_plan)["windows"] = []
    no_windows = get_window_information(no_windows_plan)

    assert no_windows.supported is True
    assert no_windows.windows == []
    assert no_windows.calculation.unsupported is False
    assert any("no windows" in warning.lower() for warning in no_windows.warnings)
    assert not any(item.metric.startswith("window_") for item in no_windows.evidence)


def test_furniture_clearance_reports_pass_fail_unknown_and_outside_room() -> None:
    plan = load_sample_plan()

    sofa = calculate_furniture_clearance(plan, "furn-sofa")
    island = calculate_furniture_clearance(plan, "furn-kitchen-island")

    assert sofa.supported is True
    assert sofa.calculation.unsupported is False
    assert sofa.available_clearance == Measurement(value=200, unit="mm", basis="measured")
    assert sofa.required_clearance == Measurement(value=600, unit="mm", basis="measured")
    assert sofa.within_room is True
    assert sofa.compliance_status == "fail"
    assert {item.metric for item in sofa.evidence} == {
        "furniture_within_room",
        "available_clearance",
        "required_clearance",
        "furniture_clearance_compliance",
    }
    assert all(item.category == "furniture_clearances" for item in sofa.evidence)

    assert island.supported is True
    assert island.available_clearance is not None
    assert island.available_clearance.value == 1200
    assert island.required_clearance is not None
    assert island.required_clearance.value == 900
    assert island.within_room is True
    assert island.compliance_status == "pass"

    missing_requirement_plan = load_sample_plan()
    furniture_by_id(missing_requirement_plan, "furn-sofa")["required_clearance_mm"] = None
    unknown = calculate_furniture_clearance(missing_requirement_plan, "furn-sofa")

    assert unknown.supported is True
    assert unknown.calculation.unsupported is True
    assert unknown.available_clearance is not None
    assert unknown.available_clearance.value == 200
    assert unknown.required_clearance is None
    assert unknown.within_room is True
    assert unknown.compliance_status == "unknown"
    assert any("required_clearance_mm" in warning for warning in unknown.warnings)

    outside_plan = load_sample_plan()
    furniture_by_id(outside_plan, "furn-sofa")["footprint"] = [
        [-100, 200],
        [3000, 200],
        [3000, 1100],
        [-100, 1100],
    ]
    outside = calculate_furniture_clearance(outside_plan, "furn-sofa")

    assert outside.supported is True
    assert outside.calculation.unsupported is True
    assert outside.available_clearance is None
    assert outside.required_clearance is not None
    assert outside.required_clearance.value == 600
    assert outside.within_room is False
    assert outside.compliance_status == "fail"
    assert any("not fully inside" in warning for warning in outside.warnings)
    within_evidence = next(
        item for item in outside.evidence if item.metric == "furniture_within_room"
    )
    assert within_evidence.value is False


def test_validate_sample_plan_reports_only_expected_window_warnings() -> None:
    plan = load_sample_plan()

    result = validate_plan_geometry(plan)

    assert isinstance(result, PlanGeometryValidationResult)
    assert result.supported is True
    assert result.calculation.unsupported is False
    assert result.valid is True
    assert result.error_count == 0
    assert result.warning_count == 5
    assert result.issue_count == 5
    assert len(result.issues) == result.issue_count
    assert all(issue.severity == "warning" for issue in result.issues)
    assert {issue.code for issue in result.issues} == {"incomplete_window_dimensions"}
    assert result.plan_hash == compute_plan_hash(plan)
    assert result.plan_hash.startswith("sha256:")

    evidence_by_metric = {item.metric: item for item in result.evidence}
    assert evidence_by_metric["plan_geometry_valid"].value is True
    assert evidence_by_metric["plan_geometry_valid"].unit == "boolean"
    assert evidence_by_metric["geometry_error_count"].value == 0
    assert evidence_by_metric["geometry_warning_count"].value == 5
    assert all(item.category == "geometry" for item in result.evidence)


def test_validate_plan_detects_invalid_geometry_and_missing_metadata() -> None:
    plan = load_sample_plan()
    room_by_id(plan, "room-bath")["polygon"] = [
        [0, 0],
        [3000, 0],
        [3000, 3000],
        [1000, 3000],
        [1000, 1000],
        [2000, 1000],
        [2000, 3000],
        [0, 3000],
    ]
    room_by_id(plan, "room-kitchen")["polygon"] = [
        [4500, 0],
        [9000, 0],
        [9000, 4200],
        [4500, 4200],
    ]
    door_by_id(plan, "door-living-kitchen")["position"] = [4900, 2000]
    window_by_id(plan, "win-living-south")["width_mm"] = 6000
    furniture_by_id(plan, "furn-sofa")["footprint"] = [
        [-100, 200],
        [3000, 200],
        [3000, 1100],
        [-100, 1100],
    ]
    furniture_by_id(plan, "furn-dining-table")["required_clearance_mm"] = None
    del plan["project"]["north_angle_deg"]

    result = validate_plan_geometry(plan)
    errors_by_code = {issue.code: issue for issue in result.issues if issue.severity == "error"}
    warnings_by_code = {issue.code: issue for issue in result.issues if issue.severity == "warning"}

    assert result.supported is True
    assert result.valid is False
    assert result.error_count == len(errors_by_code)
    assert result.warning_count == sum(1 for issue in result.issues if issue.severity == "warning")
    assert result.issue_count == result.error_count + result.warning_count
    assert result.issue_count == len(result.issues)
    assert {
        "invalid_room_polygon",
        "overlapping_rooms",
        "door_not_on_wall",
        "window_exceeds_wall",
        "furniture_outside_room",
    } <= set(errors_by_code)
    assert {
        "missing_north_angle",
        "missing_required_clearance",
        "incomplete_window_dimensions",
    } <= set(warnings_by_code)
    assert "room-bath" in errors_by_code["invalid_room_polygon"].subject_ids
    assert set(errors_by_code["overlapping_rooms"].subject_ids) == {
        "room-living",
        "room-kitchen",
    }
    assert "2100000" in errors_by_code["overlapping_rooms"].message
    assert set(errors_by_code["door_not_on_wall"].subject_ids) == {
        "door-living-kitchen",
        "wall-living-kitchen",
    }
    assert set(errors_by_code["window_exceeds_wall"].subject_ids) == {
        "win-living-south",
        "wall-living-south",
    }
    assert set(errors_by_code["furniture_outside_room"].subject_ids) == {
        "furn-sofa",
        "room-living",
    }
    evidence_by_metric = {item.metric: item for item in result.evidence}
    assert evidence_by_metric["plan_geometry_valid"].value is False
    assert evidence_by_metric["geometry_error_count"].value == result.error_count
    assert evidence_by_metric["geometry_warning_count"].value == result.warning_count


def test_tools_flag_schema_errors_unknown_ids_and_invalid_room_polygons() -> None:
    invalid_plan = load_sample_plan()
    del room_by_id(invalid_plan, "room-living")["polygon"]
    invalid_plan["unexpected_extra_field"] = "DO_NOT_ECHO_THIS_VALUE"

    dimensions = get_room_dimensions(invalid_plan, "room-living")
    validation = validate_plan_geometry(invalid_plan)

    assert dimensions.supported is False
    assert dimensions.calculation.unsupported is True
    assert dimensions.evidence == []
    assert dimensions.room_id == "room-living"
    assert any("schema validation" in warning.lower() for warning in dimensions.warnings)
    assert "DO_NOT_ECHO_THIS_VALUE" not in " ".join(dimensions.warnings)

    assert validation.supported is False
    assert validation.valid is False
    assert validation.calculation.unsupported is True
    assert validation.issue_count == 1
    assert validation.error_count == 1
    assert validation.warning_count == 0
    assert validation.issues[0].code == "schema_validation_error"
    assert "DO_NOT_ECHO_THIS_VALUE" not in validation.issues[0].message
    assert "DO_NOT_ECHO_THIS_VALUE" not in " ".join(validation.warnings)
    assert validation.plan_hash == compute_plan_hash(invalid_plan)
    assert {item.metric for item in validation.evidence} == {
        "plan_geometry_valid",
        "geometry_error_count",
        "geometry_warning_count",
    }
    assert (
        next(item for item in validation.evidence if item.metric == "plan_geometry_valid").value
        is False
    )

    plan = load_sample_plan()
    for tool in (
        get_room_dimensions,
        calculate_room_area,
        get_adjacent_rooms,
        get_room_connections,
    ):
        missing = tool(plan, "room-missing")
        assert missing.supported is False
        assert missing.calculation.unsupported is True
        assert missing.evidence == []
        assert missing.room_id == "room-missing"

    missing_furniture = calculate_furniture_clearance(plan, "furn-missing")
    assert missing_furniture.supported is False
    assert missing_furniture.calculation.unsupported is True
    assert missing_furniture.evidence == []
    assert missing_furniture.furniture_id == "furn-missing"
    assert missing_furniture.room_id is None

    invalid_room_plan = load_sample_plan()
    room_by_id(invalid_room_plan, "room-living")["polygon"] = [
        [0, 0],
        [3000, 0],
        [3000, 3000],
        [1000, 3000],
        [1000, 1000],
        [2000, 1000],
        [2000, 3000],
        [0, 3000],
    ]
    invalid_dimensions = get_room_dimensions(invalid_room_plan, "room-living")
    invalid_area = calculate_room_area(invalid_room_plan, "room-living")

    assert invalid_dimensions.supported is False
    assert invalid_dimensions.calculation.unsupported is True
    assert invalid_dimensions.evidence == []
    assert any("invalid polygon" in warning.lower() for warning in invalid_dimensions.warnings)
    assert invalid_area.supported is False
    assert invalid_area.calculation.unsupported is True
    assert invalid_area.evidence == []


def test_evidence_ids_are_deterministic_unique_and_plan_scoped() -> None:
    plan = load_sample_plan()

    first = get_window_information(plan)
    second = get_window_information(plan)
    changed_plan = load_sample_plan()
    room_by_id(changed_plan, "room-living")["polygon"] = [
        [0, 0],
        [5200, 0],
        [5200, 4200],
        [0, 4200],
    ]
    changed = get_window_information(changed_plan)

    first_ids = [item.id for item in first.evidence]
    second_ids = [item.id for item in second.evidence]
    changed_ids = [item.id for item in changed.evidence]

    assert first_ids == second_ids
    assert len(first_ids) == len(set(first_ids))
    assert len(changed_ids) == len(set(changed_ids))
    assert set(first_ids).isdisjoint(changed_ids)
    assert all(item.id.startswith("EV-") for item in first.evidence)
    assert all(item.provenance.plan_hash == compute_plan_hash(plan) for item in first.evidence)
    assert all(
        item.provenance.schema_version == "1.0"
        and item.provenance.engine == "app.geometry.tools@0.1.0"
        for item in first.evidence
    )


def test_langchain_adapter_exposes_all_geometry_tools() -> None:
    plan = load_sample_plan()
    tools = build_geometry_tools()
    by_name = {tool.name: tool for tool in tools}

    assert GEOMETRY_TOOL_NAMES == EXPECTED_TOOL_NAMES
    assert [tool.name for tool in tools] == list(EXPECTED_TOOL_NAMES)
    assert all(tool.description for tool in tools)

    dimensions_data = by_name["get_room_dimensions"].invoke(
        {"plan": plan, "room_id": "room-living"}
    )
    area_data = by_name["calculate_room_area"].invoke({"plan": plan, "room_id": "room-living"})
    adjacent_data = by_name["get_adjacent_rooms"].invoke({"plan": plan, "room_id": "room-living"})
    connections_data = by_name["get_room_connections"].invoke(
        {"plan": plan, "room_id": "room-living"}
    )
    windows_data = by_name["get_window_information"].invoke(
        {"plan": plan, "room_id": "room-primary"}
    )
    clearance_data = by_name["calculate_furniture_clearance"].invoke(
        {"plan": plan, "furniture_id": "furn-sofa"}
    )
    validation_data = by_name["validate_plan_geometry"].invoke({"plan": plan})

    for payload in (
        dimensions_data,
        area_data,
        adjacent_data,
        connections_data,
        windows_data,
        clearance_data,
        validation_data,
    ):
        assert isinstance(payload, dict)
        json.dumps(payload)

    dimensions = RoomDimensionsResult.model_validate(dimensions_data)
    area = RoomAreaResult.model_validate(area_data)
    adjacent = AdjacentRoomsResult.model_validate(adjacent_data)
    connections = RoomConnectionsResult.model_validate(connections_data)
    windows = WindowInformationResult.model_validate(windows_data)
    clearance = FurnitureClearanceResult.model_validate(clearance_data)
    validation = PlanGeometryValidationResult.model_validate(validation_data)

    assert dimensions.width is not None
    assert dimensions.width.value == 5000
    assert area.area is not None
    assert area.area.value == 21_000_000
    assert adjacent.room_id == "room-living"
    assert len(adjacent.adjacent_rooms) == 3
    assert len(connections.connections) == 4
    assert [item.window_id for item in windows.windows] == ["win-primary-north"]
    assert clearance.compliance_status == "fail"
    assert validation.valid is True

"""Deterministic architectural geometry tools with evidence and explicit units."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import shapely
from pydantic import ValidationError
from shapely.geometry import LineString, Point, Polygon

from app.geometry.evidence_builder import EvidenceBuilder, compute_plan_hash
from app.schemas.evidence import Evidence, EvidenceCategory
from app.schemas.geometry import (
    AdjacentRoomInfo,
    AdjacentRoomsResult,
    BoundingBoxMeasurement,
    CalculationDetails,
    FurnitureClearanceResult,
    GeometryIssue,
    Measurement,
    MeasurementBasis,
    PlanGeometryValidationResult,
    PointMeasurement,
    RoomAreaResult,
    RoomConnectionInfo,
    RoomConnectionsResult,
    RoomDimensionsResult,
    WindowInfo,
    WindowInformationResult,
)
from app.schemas.plan import (
    ApartmentLevel,
    ApartmentPlan,
    Coordinate,
    FurnitureObject,
    RoomGeometry,
    WallGeometry,
    WindowGeometry,
)

TOOL_GET_ROOM_DIMENSIONS = "get_room_dimensions"
TOOL_CALCULATE_ROOM_AREA = "calculate_room_area"
TOOL_GET_ADJACENT_ROOMS = "get_adjacent_rooms"
TOOL_GET_ROOM_CONNECTIONS = "get_room_connections"
TOOL_GET_WINDOW_INFORMATION = "get_window_information"
TOOL_CALCULATE_FURNITURE_CLEARANCE = "calculate_furniture_clearance"
TOOL_VALIDATE_PLAN_GEOMETRY = "validate_plan_geometry"

TOOL_NAMES: tuple[str, ...] = (
    TOOL_GET_ROOM_DIMENSIONS,
    TOOL_CALCULATE_ROOM_AREA,
    TOOL_GET_ADJACENT_ROOMS,
    TOOL_GET_ROOM_CONNECTIONS,
    TOOL_GET_WINDOW_INFORMATION,
    TOOL_CALCULATE_FURNITURE_CLEARANCE,
    TOOL_VALIDATE_PLAN_GEOMETRY,
)

_MAX_WARNINGS = 100
_WARNING_CAPACITY = _MAX_WARNINGS - 1
_MAX_EVIDENCE = 200
_MAX_ISSUES = 1000
_ISSUE_CAPACITY = _MAX_ISSUES - 1
_METRIC_PRECISION = 6
_LENGTH_EPSILON_MM = 1e-6
_AREA_EPSILON_MM2 = 1e-6
_ATTACHMENT_TOLERANCE_MM = 1e-3


@dataclass(frozen=True, slots=True)
class _PlanContext:
    """Parsed plan or the schema validation failure that prevented parsing."""

    plan: ApartmentPlan | None
    plan_hash: str
    evidence_builder: EvidenceBuilder
    validation_error: str | None = None


class _WarningLog:
    """Collect bounded, de-duplicated warnings for a tool result."""

    def __init__(self) -> None:
        self._items: list[str] = []
        self._dropped = 0

    def add(self, message: str) -> None:
        """Add one warning while keeping the result within schema limits."""
        cleaned = message.strip()
        if not cleaned or cleaned in self._items:
            return
        if len(self._items) < _WARNING_CAPACITY:
            self._items.append(cleaned)
            return
        self._dropped += 1

    def as_list(self) -> list[str]:
        """Return collected warnings plus a bounded truncation notice if needed."""
        if self._dropped:
            return [
                *self._items,
                f"{self._dropped} additional warning(s) omitted from this result.",
            ]
        return list(self._items)


class _EvidenceLog:
    """Collect plan-scoped evidence while enforcing the result size cap."""

    def __init__(self, builder: EvidenceBuilder) -> None:
        self._builder = builder
        self._items: list[Evidence] = []
        self._dropped = 0

    def add(
        self,
        *,
        category: EvidenceCategory,
        subject_ids: Iterable[str],
        metric: str,
        value: float | bool | str,
        unit: str,
        method: str,
        limitations: Iterable[str] = (),
    ) -> None:
        """Build and collect one evidence record, or count it as omitted."""
        if len(self._items) >= _MAX_EVIDENCE:
            self._dropped += 1
            return
        self._items.append(
            self._builder.build(
                category=category,
                subject_ids=subject_ids,
                metric=metric,
                value=value,
                unit=unit,
                method=method,
                limitations=limitations,
            )
        )

    @property
    def items(self) -> list[Evidence]:
        """Return the collected evidence records in creation order."""
        return list(self._items)

    @property
    def dropped(self) -> int:
        """Return the number of evidence records omitted by the size cap."""
        return self._dropped


class _IssueCollector:
    """Collect validation issues while enforcing the issue list size cap."""

    def __init__(self) -> None:
        self._items: list[GeometryIssue] = []
        self._dropped = 0

    def add(
        self,
        code: str,
        message: str,
        *,
        severity: Literal["error", "warning"] = "error",
        subject_ids: Iterable[str] = (),
    ) -> None:
        """Add one issue, counting overflow for a final truncation notice."""
        if len(self._items) >= _ISSUE_CAPACITY:
            self._dropped += 1
            return
        self._items.append(
            GeometryIssue(
                code=code,
                message=_clip(message, 1000),
                severity=severity,
                subject_ids=list(subject_ids),
            )
        )

    def finish(self) -> tuple[list[GeometryIssue], int]:
        """Return all stored issues plus a summary issue when truncated."""
        issues = list(self._items)
        dropped = self._dropped
        if dropped:
            issues.append(
                GeometryIssue(
                    code="additional_issues_omitted",
                    message=(
                        f"{dropped} additional issue(s) were omitted after the first "
                        f"{_ISSUE_CAPACITY} issues."
                    ),
                    severity="warning",
                    subject_ids=[],
                )
            )
        return issues, dropped


def get_room_dimensions(
    plan: ApartmentPlan | Mapping[str, Any],
    room_id: str,
) -> RoomDimensionsResult:
    """Measure axis-aligned width and depth of one room polygon in millimetres."""
    context = _load_plan(plan)
    if context.plan is None:
        warnings = _WarningLog()
        warnings.add(_schema_validation_warning(context))
        calculation = _failure_calculation(
            TOOL_GET_ROOM_DIMENSIONS,
            "No dimensions were calculated because the plan failed schema validation.",
            inputs={"room_id": room_id},
            limitations=[
                "Plan schema validation must succeed before room dimensions can be measured."
            ],
        )
        return RoomDimensionsResult(
            tool=TOOL_GET_ROOM_DIMENSIONS,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            room_id=room_id,
        )

    found = _find_room(context.plan, room_id)
    if found is None:
        warnings = _WarningLog()
        warnings.add(f"Room '{room_id}' was not found in the supplied plan.")
        calculation = _failure_calculation(
            TOOL_GET_ROOM_DIMENSIONS,
            "No dimensions were calculated because the room identifier was not found.",
            inputs={"room_id": room_id},
            limitations=["Only room identifiers present in the plan can be measured."],
        )
        return RoomDimensionsResult(
            tool=TOOL_GET_ROOM_DIMENSIONS,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            room_id=room_id,
        )

    room, level = found
    room_poly = _to_polygon(room.polygon)
    if not _polygon_valid(room_poly):
        warnings = _WarningLog()
        warnings.add(
            f"Room '{room.id}' has an invalid polygon: {_validity_reason(room_poly)}; "
            "dimensions were not calculated."
        )
        calculation = _failure_calculation(
            TOOL_GET_ROOM_DIMENSIONS,
            "No dimensions were calculated because the room polygon is not a valid simple polygon.",
            inputs={"room_id": room.id, "level_id": level.id},
            limitations=["Invalid room polygons cannot be measured reliably."],
        )
        return RoomDimensionsResult(
            tool=TOOL_GET_ROOM_DIMENSIONS,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            room_id=room.id,
            room_name=room.name,
            room_type=room.type,
        )

    min_x, min_y, max_x, max_y = _polygon_bounds(room_poly)
    width = max_x - min_x
    depth = max_y - min_y
    if not (math.isfinite(width) and math.isfinite(depth)) or width <= 0 or depth <= 0:
        warnings = _WarningLog()
        warnings.add(
            f"Room '{room.id}' produced non-finite or non-positive envelope dimensions; "
            "dimensions were not reported."
        )
        calculation = _failure_calculation(
            TOOL_GET_ROOM_DIMENSIONS,
            "No dimensions were calculated because the room envelope is non-finite or degenerate.",
            inputs={"room_id": room.id, "level_id": level.id},
            limitations=["Room coordinates must produce a finite, positive bounding box."],
        )
        return RoomDimensionsResult(
            tool=TOOL_GET_ROOM_DIMENSIONS,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            room_id=room.id,
            room_name=room.name,
            room_type=room.type,
        )

    units = context.plan.project.units
    limitation = (
        "Width and depth are axis-aligned bounding-box extents; non-rectangular rooms "
        "may have smaller local dimensions."
    )
    width_measurement = _measurement(width, units)
    depth_measurement = _measurement(depth, units)
    bounding_box = BoundingBoxMeasurement(
        min_x=_measurement(min_x, units),
        max_x=_measurement(max_x, units),
        min_y=_measurement(min_y, units),
        max_y=_measurement(max_y, units),
    )
    evidence = _EvidenceLog(context.evidence_builder)
    evidence.add(
        category="geometry",
        subject_ids=[room.id],
        metric="room_width",
        value=width_measurement.value,
        unit=units,
        method="Shapely axis-aligned room bounding box: width = max_x - min_x.",
        limitations=[limitation],
    )
    evidence.add(
        category="geometry",
        subject_ids=[room.id],
        metric="room_depth",
        value=depth_measurement.value,
        unit=units,
        method="Shapely axis-aligned room bounding box: depth = max_y - min_y.",
        limitations=[limitation],
    )
    calculation = CalculationDetails(
        tool=TOOL_GET_ROOM_DIMENSIONS,
        method=(
            "Construct the room polygon with Shapely and measure its axis-aligned "
            "bounding-box extents."
        ),
        formula="width = max_x - min_x; depth = max_y - min_y",
        inputs={
            "room_id": room.id,
            "level_id": level.id,
            "min_x": _clean_metric(min_x),
            "max_x": _clean_metric(max_x),
            "min_y": _clean_metric(min_y),
            "max_y": _clean_metric(max_y),
        },
        limitations=[limitation],
    )
    return RoomDimensionsResult(
        tool=TOOL_GET_ROOM_DIMENSIONS,
        calculation=calculation,
        evidence=evidence.items,
        room_id=room.id,
        room_name=room.name,
        room_type=room.type,
        width=width_measurement,
        depth=depth_measurement,
        bounding_box=bounding_box,
    )


def calculate_room_area(
    plan: ApartmentPlan | Mapping[str, Any],
    room_id: str,
) -> RoomAreaResult:
    """Measure planar floor area of one room polygon in square millimetres."""
    context = _load_plan(plan)
    if context.plan is None:
        warnings = _WarningLog()
        warnings.add(_schema_validation_warning(context))
        calculation = _failure_calculation(
            TOOL_CALCULATE_ROOM_AREA,
            "No area was calculated because the plan failed schema validation.",
            inputs={"room_id": room_id},
            limitations=["Plan schema validation must succeed before room area can be measured."],
        )
        return RoomAreaResult(
            tool=TOOL_CALCULATE_ROOM_AREA,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            room_id=room_id,
        )

    found = _find_room(context.plan, room_id)
    if found is None:
        warnings = _WarningLog()
        warnings.add(f"Room '{room_id}' was not found in the supplied plan.")
        calculation = _failure_calculation(
            TOOL_CALCULATE_ROOM_AREA,
            "No area was calculated because the room identifier was not found.",
            inputs={"room_id": room_id},
            limitations=["Only room identifiers present in the plan can be measured."],
        )
        return RoomAreaResult(
            tool=TOOL_CALCULATE_ROOM_AREA,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            room_id=room_id,
        )

    room, level = found
    room_poly = _to_polygon(room.polygon)
    if not _polygon_valid(room_poly):
        warnings = _WarningLog()
        warnings.add(
            f"Room '{room.id}' has an invalid polygon: {_validity_reason(room_poly)}; "
            "area was not calculated."
        )
        calculation = _failure_calculation(
            TOOL_CALCULATE_ROOM_AREA,
            "No area was calculated because the room polygon is not a valid simple polygon.",
            inputs={"room_id": room.id, "level_id": level.id},
            limitations=["Invalid room polygons do not have a reliable planar area."],
        )
        return RoomAreaResult(
            tool=TOOL_CALCULATE_ROOM_AREA,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            room_id=room.id,
            room_name=room.name,
        )

    area = _polygon_area(room_poly)
    if not math.isfinite(area) or area <= 0:
        warnings = _WarningLog()
        warnings.add(
            f"Room '{room.id}' produced a non-finite or non-positive area; area was not reported."
        )
        calculation = _failure_calculation(
            TOOL_CALCULATE_ROOM_AREA,
            "No area was calculated because the planar area is non-finite or non-positive.",
            inputs={"room_id": room.id, "level_id": level.id},
            limitations=["Room coordinates must enclose a finite, positive area."],
        )
        return RoomAreaResult(
            tool=TOOL_CALCULATE_ROOM_AREA,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            room_id=room.id,
            room_name=room.name,
        )

    units = context.plan.project.units
    area_unit = f"{units}^2"
    limitation = (
        "Area is measured from the room polygon only; wall thickness and openings are not deducted."
    )
    area_measurement = _measurement(area, area_unit)
    evidence = _EvidenceLog(context.evidence_builder)
    evidence.add(
        category="geometry",
        subject_ids=[room.id],
        metric="room_area",
        value=area_measurement.value,
        unit=area_unit,
        method="Shapely planar area of the room polygon.",
        limitations=[limitation],
    )
    calculation = CalculationDetails(
        tool=TOOL_CALCULATE_ROOM_AREA,
        method="Construct the room polygon with Shapely and compute its planar area.",
        formula="area = planar area enclosed by the room polygon",
        inputs={
            "room_id": room.id,
            "level_id": level.id,
            "polygon_vertex_count": len(room.polygon),
        },
        limitations=[limitation],
    )
    return RoomAreaResult(
        tool=TOOL_CALCULATE_ROOM_AREA,
        calculation=calculation,
        evidence=evidence.items,
        room_id=room.id,
        room_name=room.name,
        area=area_measurement,
    )


def get_adjacent_rooms(
    plan: ApartmentPlan | Mapping[str, Any],
    room_id: str,
) -> AdjacentRoomsResult:
    """Find same-level rooms sharing a positive-length boundary with one room."""
    context = _load_plan(plan)
    if context.plan is None:
        warnings = _WarningLog()
        warnings.add(_schema_validation_warning(context))
        calculation = _failure_calculation(
            TOOL_GET_ADJACENT_ROOMS,
            "Adjacency was not calculated because the plan failed schema validation.",
            inputs={"room_id": room_id},
            limitations=["Plan schema validation must succeed before adjacency can be measured."],
        )
        return AdjacentRoomsResult(
            tool=TOOL_GET_ADJACENT_ROOMS,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            room_id=room_id,
        )

    found = _find_room(context.plan, room_id)
    if found is None:
        warnings = _WarningLog()
        warnings.add(f"Room '{room_id}' was not found in the supplied plan.")
        calculation = _failure_calculation(
            TOOL_GET_ADJACENT_ROOMS,
            "Adjacency was not calculated because the room identifier was not found.",
            inputs={"room_id": room_id},
            limitations=["Only room identifiers present in the plan can be analysed."],
        )
        return AdjacentRoomsResult(
            tool=TOOL_GET_ADJACENT_ROOMS,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            room_id=room_id,
        )

    room, level = found
    room_poly = _to_polygon(room.polygon)
    if not _polygon_valid(room_poly):
        warnings = _WarningLog()
        warnings.add(
            f"Room '{room.id}' has an invalid polygon: {_validity_reason(room_poly)}; "
            "adjacency was not calculated."
        )
        calculation = _failure_calculation(
            TOOL_GET_ADJACENT_ROOMS,
            "Adjacency was not calculated because the room polygon is not a valid simple polygon.",
            inputs={"room_id": room.id, "level_id": level.id},
            limitations=["Adjacency requires valid room polygons."],
        )
        return AdjacentRoomsResult(
            tool=TOOL_GET_ADJACENT_ROOMS,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            room_id=room.id,
        )

    units = context.plan.project.units
    limitation = (
        "Adjacency requires a positive-length shared polygon boundary between rooms on "
        "the same level; point contact is excluded and wall thickness or openings are ignored."
    )
    warnings = _WarningLog()
    evidence = _EvidenceLog(context.evidence_builder)
    adjacent_rooms: list[AdjacentRoomInfo] = []
    incomplete = False

    for other in level.rooms:
        if other.id == room.id:
            continue
        other_poly = _to_polygon(other.polygon)
        if not _polygon_valid(other_poly):
            warnings.add(
                f"Room '{other.id}' has an invalid polygon and was excluded from adjacency "
                "calculations."
            )
            incomplete = True
            continue
        shared_length = _intersection_length(room_poly, other_poly)
        if not math.isfinite(shared_length):
            warnings.add(
                f"Shared boundary length between rooms '{room.id}' and '{other.id}' was not "
                "finite and was excluded."
            )
            incomplete = True
            continue
        shared = _clean_metric(shared_length)
        if shared <= _LENGTH_EPSILON_MM:
            continue
        shared_measurement = _measurement(shared, units)
        adjacent_rooms.append(
            AdjacentRoomInfo(
                room_id=other.id,
                room_name=other.name,
                room_type=other.type,
                shared_boundary_length=shared_measurement,
            )
        )
        evidence.add(
            category="adjacency",
            subject_ids=[room.id, other.id],
            metric="shared_boundary_length",
            value=shared_measurement.value,
            unit=units,
            method=(
                "Shapely length of the intersection between same-level room polygon boundaries."
            ),
            limitations=[limitation],
        )

    limitations = [limitation]
    if incomplete:
        limitations.append(
            "At least one room polygon was invalid or not measurable, so the adjacency list "
            "may be incomplete."
        )
        warnings.add(
            "Adjacency results may be incomplete because one or more other room polygons "
            "could not be measured."
        )
    _add_evidence_limit_notice(evidence, warnings, limitations)

    notes: list[str] = []
    if not adjacent_rooms:
        notes.append(
            f"No other room on level '{level.id}' shares a positive-length boundary with "
            f"room '{room.id}'."
        )
    calculation = CalculationDetails(
        tool=TOOL_GET_ADJACENT_ROOMS,
        method=(
            "Intersect the queried room polygon boundary with each other same-level room "
            "boundary using Shapely and measure the shared boundary length."
        ),
        formula="shared_boundary_length = length(boundary(room) intersection boundary(other))",
        inputs={
            "room_id": room.id,
            "level_id": level.id,
            "candidate_room_count": max(0, len(level.rooms) - 1),
            "adjacent_room_count": len(adjacent_rooms),
        },
        unsupported=incomplete,
        limitations=limitations,
        notes=notes,
    )
    return AdjacentRoomsResult(
        tool=TOOL_GET_ADJACENT_ROOMS,
        warnings=warnings.as_list(),
        calculation=calculation,
        evidence=evidence.items,
        room_id=room.id,
        adjacent_rooms=adjacent_rooms,
    )


def get_room_connections(
    plan: ApartmentPlan | Mapping[str, Any],
    room_id: str,
) -> RoomConnectionsResult:
    """List doors that explicitly connect one room to another space."""
    context = _load_plan(plan)
    if context.plan is None:
        warnings = _WarningLog()
        warnings.add(_schema_validation_warning(context))
        calculation = _failure_calculation(
            TOOL_GET_ROOM_CONNECTIONS,
            "Connections were not calculated because the plan failed schema validation.",
            inputs={"room_id": room_id},
            limitations=["Plan schema validation must succeed before connections can be read."],
        )
        return RoomConnectionsResult(
            tool=TOOL_GET_ROOM_CONNECTIONS,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            room_id=room_id,
        )

    found = _find_room(context.plan, room_id)
    if found is None:
        warnings = _WarningLog()
        warnings.add(f"Room '{room_id}' was not found in the supplied plan.")
        calculation = _failure_calculation(
            TOOL_GET_ROOM_CONNECTIONS,
            "Connections were not calculated because the room identifier was not found.",
            inputs={"room_id": room_id},
            limitations=["Only room identifiers present in the plan can be analysed."],
        )
        return RoomConnectionsResult(
            tool=TOOL_GET_ROOM_CONNECTIONS,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            room_id=room_id,
        )

    room, room_level = found
    units = context.plan.project.units
    rooms_by_id = _rooms_by_id(context.plan)
    limitation = (
        "Connection widths are read from supplied door records; door swings, thresholds, "
        "and route clearances are not modeled."
    )
    warnings = _WarningLog()
    evidence = _EvidenceLog(context.evidence_builder)
    connections: list[RoomConnectionInfo] = []

    for level in context.plan.levels:
        for door in level.doors:
            if room.id not in door.connects:
                continue
            other_space_id = door.connects[1] if door.connects[0] == room.id else door.connects[0]
            other_room = rooms_by_id.get(other_space_id)
            width = _measurement(door.width_mm, units)
            connections.append(
                RoomConnectionInfo(
                    door_id=door.id,
                    door_type=door.type,
                    wall_id=door.wall_id,
                    connects=list(door.connects),
                    other_space_id=other_space_id,
                    other_room_name=other_room.name if other_room is not None else None,
                    width=width,
                )
            )
            evidence.add(
                category="circulation",
                subject_ids=[room.id, door.id],
                metric="door_width",
                value=width.value,
                unit=units,
                method=(
                    "Door width is read from the supplied door record connecting the room "
                    "to another space."
                ),
                limitations=[limitation],
            )

    limitations = [limitation]
    _add_evidence_limit_notice(evidence, warnings, limitations)
    notes: list[str] = []
    if not connections:
        notes.append(
            f"No doors in the plan declare a connection involving room '{room.id}'; "
            "absence from the plan does not prove the room has no access."
        )
    calculation = CalculationDetails(
        tool=TOOL_GET_ROOM_CONNECTIONS,
        method=(
            "Select doors whose connects field includes the queried room and report the "
            "other connected space and supplied door width."
        ),
        inputs={
            "room_id": room.id,
            "level_id": room_level.id,
            "connection_count": len(connections),
        },
        limitations=limitations,
        notes=notes,
    )
    return RoomConnectionsResult(
        tool=TOOL_GET_ROOM_CONNECTIONS,
        warnings=warnings.as_list(),
        calculation=calculation,
        evidence=evidence.items,
        room_id=room.id,
        connections=connections,
    )


def get_window_information(
    plan: ApartmentPlan | Mapping[str, Any],
    room_id: str | None = None,
) -> WindowInformationResult:
    """Report windows declared in the plan without inferring missing window locations."""
    context = _load_plan(plan)
    if context.plan is None:
        warnings = _WarningLog()
        warnings.add(_schema_validation_warning(context))
        calculation = _failure_calculation(
            TOOL_GET_WINDOW_INFORMATION,
            "Window information was not calculated because the plan failed schema validation.",
            inputs={"room_id": room_id},
            limitations=["Plan schema validation must succeed before windows can be reported."],
        )
        return WindowInformationResult(
            tool=TOOL_GET_WINDOW_INFORMATION,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            room_id=room_id,
        )

    plan_obj = context.plan
    rooms_by_id = _rooms_by_id(plan_obj)
    if room_id is not None and room_id not in rooms_by_id:
        warnings = _WarningLog()
        warnings.add(f"Room '{room_id}' was not found in the supplied plan.")
        calculation = _failure_calculation(
            TOOL_GET_WINDOW_INFORMATION,
            "Window information was not calculated because the room identifier was not found.",
            inputs={"room_id": room_id},
            limitations=["Only room identifiers present in the plan can be filtered."],
        )
        return WindowInformationResult(
            tool=TOOL_GET_WINDOW_INFORMATION,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            room_id=room_id,
        )

    units = plan_obj.project.units
    north_measurement = _north_angle_measurement(plan_obj)
    north_missing = plan_obj.project.north_angle_deg is None
    warnings = _WarningLog()
    limitations = [
        "Only windows explicitly present in the supplied plan are reported; missing window "
        "locations are never inferred.",
        "Cardinal window directions and external obstructions are not derived from "
        "orientation_deg.",
    ]
    if north_missing:
        warnings.add(
            "Project north_angle_deg is missing; north_angle is None and no north orientation "
            "is assumed."
        )
        limitations.append(
            "North angle is unknown; orientation-dependent daylight or compass conclusions "
            "are unsupported."
        )

    evidence = _EvidenceLog(context.evidence_builder)
    if north_measurement is not None:
        evidence.add(
            category="geometry",
            subject_ids=[plan_obj.project.id],
            metric="north_angle",
            value=north_measurement.value,
            unit="deg",
            method="Project metadata north_angle_deg reported exactly as supplied.",
            limitations=["North angle is plan metadata; true-north alignment is not verified."],
        )

    selected_windows = [
        window
        for level in plan_obj.levels
        for window in level.windows
        if room_id is None or window.room_id == room_id
    ]
    windows: list[WindowInfo] = []
    missing_any = False
    for window in selected_windows:
        room = rooms_by_id.get(window.room_id)
        missing_dimensions = _window_missing_dimensions(window)
        if missing_dimensions:
            missing_any = True
            warnings.add(
                f"Window '{window.id}' is missing {', '.join(missing_dimensions)}; the missing "
                "dimensions were not estimated."
            )
        width = _measurement(window.width_mm, units)
        height = _measurement(window.height_mm, units) if window.height_mm is not None else None
        sill_height = (
            _measurement(window.sill_height_mm, units)
            if window.sill_height_mm is not None
            else None
        )
        orientation = _measurement(window.orientation_deg, "deg")
        position = PointMeasurement(
            x=_measurement(window.position[0], units),
            y=_measurement(window.position[1], units),
        )
        windows.append(
            WindowInfo(
                window_id=window.id,
                room_id=window.room_id,
                room_name=room.name if room is not None else None,
                wall_id=window.wall_id,
                width=width,
                height=height,
                sill_height=sill_height,
                orientation=orientation,
                position=position,
                missing_dimensions=missing_dimensions,
            )
        )
        evidence.add(
            category="daylight",
            subject_ids=[window.room_id, window.id],
            metric="window_width",
            value=width.value,
            unit=units,
            method="Window width read from the supplied window record.",
            limitations=["Width is read from the plan; glazing and frame details are not modeled."],
        )
        evidence.add(
            category="daylight",
            subject_ids=[window.room_id, window.id],
            metric="window_orientation",
            value=orientation.value,
            unit="deg",
            method=(
                "Window orientation_deg reported as supplied; cardinal direction is not inferred."
            ),
            limitations=[
                "Orientation is reported in the plan's angular convention without conversion "
                "to a compass bearing."
            ],
        )
        if height is not None:
            evidence.add(
                category="daylight",
                subject_ids=[window.room_id, window.id],
                metric="window_height",
                value=height.value,
                unit=units,
                method="Window height read from the supplied window record.",
                limitations=[
                    "Height is read from the plan; glazing and frame details are not modeled."
                ],
            )
        if sill_height is not None:
            evidence.add(
                category="daylight",
                subject_ids=[window.room_id, window.id],
                metric="window_sill_height",
                value=sill_height.value,
                unit=units,
                method="Window sill height read from the supplied window record.",
                limitations=[
                    "Sill height is read from the plan; floor levelness and exterior grade are "
                    "not modeled."
                ],
            )

    if missing_any:
        limitations.append(
            "One or more windows are missing height_mm or sill_height_mm; window area, sill "
            "compliance, and daylight ratios are unsupported for those windows."
        )
    notes: list[str] = []
    if not windows:
        if room_id is not None:
            warnings.add(
                f"No windows are declared for room '{room_id}' in the plan; no window "
                "locations were inferred."
            )
            notes.append(
                f"The plan contains no declared windows for room '{room_id}'; an empty list "
                "does not prove the room has no windows."
            )
        else:
            warnings.add("No windows are declared in the plan; no window locations were inferred.")
            notes.append(
                "The plan contains no declared windows; an empty list does not prove the "
                "apartment has no windows."
            )
    _add_evidence_limit_notice(evidence, warnings, limitations)

    calculation = CalculationDetails(
        tool=TOOL_GET_WINDOW_INFORMATION,
        method=(
            "Select windows explicitly declared in the plan, optionally filtered by room_id, "
            "and report supplied dimensions, orientation, and position without filling gaps."
        ),
        inputs={
            "room_id": room_id,
            "window_count": len(windows),
            "north_angle_supplied": not north_missing,
        },
        unsupported=north_missing or missing_any,
        limitations=limitations,
        notes=notes,
    )
    return WindowInformationResult(
        tool=TOOL_GET_WINDOW_INFORMATION,
        warnings=warnings.as_list(),
        calculation=calculation,
        evidence=evidence.items,
        room_id=room_id,
        north_angle=north_measurement,
        windows=windows,
    )


def calculate_furniture_clearance(
    plan: ApartmentPlan | Mapping[str, Any],
    furniture_id: str,
) -> FurnitureClearanceResult:
    """Measure minimum furniture-to-room-boundary clearance and compare the requirement."""
    context = _load_plan(plan)
    if context.plan is None:
        warnings = _WarningLog()
        warnings.add(_schema_validation_warning(context))
        calculation = _failure_calculation(
            TOOL_CALCULATE_FURNITURE_CLEARANCE,
            "Clearance was not calculated because the plan failed schema validation.",
            inputs={"furniture_id": furniture_id},
            limitations=["Plan schema validation must succeed before clearance can be measured."],
        )
        return FurnitureClearanceResult(
            tool=TOOL_CALCULATE_FURNITURE_CLEARANCE,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            furniture_id=furniture_id,
        )

    found = _find_furniture(context.plan, furniture_id)
    if found is None:
        warnings = _WarningLog()
        warnings.add(f"Furniture '{furniture_id}' was not found in the supplied plan.")
        calculation = _failure_calculation(
            TOOL_CALCULATE_FURNITURE_CLEARANCE,
            "Clearance was not calculated because the furniture identifier was not found.",
            inputs={"furniture_id": furniture_id},
            limitations=["Only furniture identifiers present in the plan can be analysed."],
        )
        return FurnitureClearanceResult(
            tool=TOOL_CALCULATE_FURNITURE_CLEARANCE,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            furniture_id=furniture_id,
        )

    item, furniture_level = found
    found_room = _find_room(context.plan, item.room_id)
    if found_room is None:
        warnings = _WarningLog()
        warnings.add(
            f"Furniture '{item.id}' references room '{item.room_id}', which was not found in "
            "the plan."
        )
        calculation = _failure_calculation(
            TOOL_CALCULATE_FURNITURE_CLEARANCE,
            "Clearance was not calculated because the furniture's assigned room was not found.",
            inputs={"furniture_id": item.id, "room_id": item.room_id},
            limitations=["Furniture clearance requires the assigned room polygon."],
        )
        return FurnitureClearanceResult(
            tool=TOOL_CALCULATE_FURNITURE_CLEARANCE,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            furniture_id=item.id,
            furniture_type=item.type,
            room_id=item.room_id,
        )

    room, room_level = found_room
    if furniture_level.id != room_level.id:
        warnings = _WarningLog()
        warnings.add(
            f"Furniture '{item.id}' on level '{furniture_level.id}' is assigned to room "
            f"'{room.id}' on level '{room_level.id}'; cross-level clearance was not calculated."
        )
        calculation = _failure_calculation(
            TOOL_CALCULATE_FURNITURE_CLEARANCE,
            "Clearance was not calculated because furniture and room are on different levels.",
            inputs={
                "furniture_id": item.id,
                "room_id": room.id,
                "furniture_level_id": furniture_level.id,
                "room_level_id": room_level.id,
            },
            limitations=["Furniture clearance is only defined within a single level."],
        )
        return FurnitureClearanceResult(
            tool=TOOL_CALCULATE_FURNITURE_CLEARANCE,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            furniture_id=item.id,
            furniture_type=item.type,
            room_id=room.id,
        )

    room_poly = _to_polygon(room.polygon)
    if not _polygon_valid(room_poly):
        warnings = _WarningLog()
        warnings.add(
            f"Room '{room.id}' has an invalid polygon: {_validity_reason(room_poly)}; "
            "clearance was not calculated."
        )
        calculation = _failure_calculation(
            TOOL_CALCULATE_FURNITURE_CLEARANCE,
            "Clearance was not calculated because the room polygon is not a valid simple polygon.",
            inputs={"furniture_id": item.id, "room_id": room.id, "level_id": room_level.id},
            limitations=["Furniture clearance requires a valid room polygon."],
        )
        return FurnitureClearanceResult(
            tool=TOOL_CALCULATE_FURNITURE_CLEARANCE,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            furniture_id=item.id,
            furniture_type=item.type,
            room_id=room.id,
        )

    footprint = _to_polygon(item.footprint)
    if not _polygon_valid(footprint):
        warnings = _WarningLog()
        warnings.add(
            f"Furniture '{item.id}' has an invalid footprint polygon: "
            f"{_validity_reason(footprint)}; clearance was not calculated."
        )
        calculation = _failure_calculation(
            TOOL_CALCULATE_FURNITURE_CLEARANCE,
            "Clearance was not calculated because the furniture footprint is not a valid "
            "simple polygon.",
            inputs={"furniture_id": item.id, "room_id": room.id, "level_id": room_level.id},
            limitations=["Furniture clearance requires a valid footprint polygon."],
        )
        return FurnitureClearanceResult(
            tool=TOOL_CALCULATE_FURNITURE_CLEARANCE,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            furniture_id=item.id,
            furniture_type=item.type,
            room_id=room.id,
        )

    units = context.plan.project.units
    base_limitation = (
        "Available clearance is the minimum planar distance between the furniture footprint "
        "and any edge of the room polygon; it does not model doors, windows, other furniture, "
        "or circulation paths."
    )
    limitations = [base_limitation]
    warnings = _WarningLog()
    evidence = _EvidenceLog(context.evidence_builder)
    required_clearance = (
        _measurement(item.required_clearance_mm, units)
        if item.required_clearance_mm is not None
        else None
    )
    within_room = bool(room_poly.covers(footprint))
    available_clearance: Measurement | None = None
    compliance_status: Literal["pass", "fail", "unknown"] = "unknown"
    calculation_unsupported = required_clearance is None

    if within_room:
        raw_clearance = float(footprint.distance(room_poly.boundary))
        if not math.isfinite(raw_clearance):
            warnings.add(
                f"Clearance for furniture '{item.id}' in room '{room.id}' was not finite and "
                "could not be reported."
            )
            limitations.append(
                "A non-finite clearance could not be compared with the required clearance."
            )
            calculation_unsupported = True
        else:
            available_clearance = _measurement(raw_clearance, units)
    else:
        warnings.add(
            f"Furniture '{item.id}' footprint is not fully inside room '{room.id}'; available "
            "clearance is undefined and compliance is marked fail."
        )
        limitations.append(
            "Furniture that is not fully contained in its room fails placement; no available "
            "clearance is reported."
        )
        compliance_status = "fail"
        calculation_unsupported = True

    evidence.add(
        category="furniture_clearances",
        subject_ids=[item.id, room.id],
        metric="furniture_within_room",
        value=within_room,
        unit="boolean",
        method="Shapely covers check: the footprint must be fully contained in the room polygon.",
        limitations=[
            "Containment permits the footprint to touch the room boundary, which yields zero "
            "available clearance."
        ],
    )
    if available_clearance is not None:
        evidence.add(
            category="furniture_clearances",
            subject_ids=[item.id, room.id],
            metric="available_clearance",
            value=available_clearance.value,
            unit=units,
            method=(
                "Minimum planar distance between the furniture footprint boundary and the room "
                "boundary using Shapely."
            ),
            limitations=[base_limitation],
        )
    if required_clearance is not None:
        evidence.add(
            category="furniture_clearances",
            subject_ids=[item.id, room.id],
            metric="required_clearance",
            value=required_clearance.value,
            unit=units,
            method="Required clearance is read from the supplied furniture record.",
            limitations=[
                "Required clearance is reported as supplied; it is not derived from furniture "
                "type or building code."
            ],
        )

    if within_room and available_clearance is not None and required_clearance is not None:
        compliance_status = (
            "pass" if available_clearance.value >= required_clearance.value else "fail"
        )
    elif within_room and required_clearance is None:
        warnings.add(
            f"Furniture '{item.id}' has no required_clearance_mm; compliance was not determined "
            "and no requirement was assumed."
        )
        limitations.append(
            "No required clearance is supplied, so pass/fail compliance is unsupported."
        )
        calculation_unsupported = True

    if compliance_status == "unknown":
        status_method = (
            "Compliance was not computed because a required or available clearance is missing "
            "or undefined."
        )
    else:
        status_method = (
            "Compliance requires the footprint to be inside the room and available_clearance "
            ">= required_clearance."
        )
    evidence.add(
        category="furniture_clearances",
        subject_ids=[item.id, room.id],
        metric="furniture_clearance_compliance",
        value=compliance_status,
        unit="status",
        method=status_method,
        limitations=[
            "Compliance is limited to the minimum room-boundary clearance and excludes doors, "
            "windows, other furniture, and circulation routes."
        ],
    )
    _add_evidence_limit_notice(evidence, warnings, limitations)

    formula = (
        "compliant = within_room and available_clearance >= required_clearance"
        if required_clearance is not None
        else None
    )
    calculation = CalculationDetails(
        tool=TOOL_CALCULATE_FURNITURE_CLEARANCE,
        method=(
            "Check furniture containment in its assigned room, measure the minimum planar "
            "distance from the footprint boundary to the room boundary with Shapely, and "
            "compare it with required_clearance_mm when supplied."
        ),
        formula=formula,
        inputs={
            "furniture_id": item.id,
            "room_id": room.id,
            "furniture_level_id": furniture_level.id,
            "room_level_id": room_level.id,
            "within_room": within_room,
            "required_clearance_mm": (
                required_clearance.value if required_clearance is not None else None
            ),
            "available_clearance_mm": (
                available_clearance.value if available_clearance is not None else None
            ),
        },
        unsupported=calculation_unsupported,
        limitations=limitations,
        notes=[],
    )
    return FurnitureClearanceResult(
        tool=TOOL_CALCULATE_FURNITURE_CLEARANCE,
        warnings=warnings.as_list(),
        calculation=calculation,
        evidence=evidence.items,
        furniture_id=item.id,
        furniture_type=item.type,
        room_id=room.id,
        available_clearance=available_clearance,
        required_clearance=required_clearance,
        within_room=within_room,
        compliance_status=compliance_status,
    )


def validate_plan_geometry(
    plan: ApartmentPlan | Mapping[str, Any],
) -> PlanGeometryValidationResult:
    """Validate plan schema and check deterministic geometric consistency."""
    context = _load_plan(plan)
    collector = _IssueCollector()
    warnings = _WarningLog()
    evidence = _EvidenceLog(context.evidence_builder)

    if context.plan is None:
        detail = context.validation_error or "unknown validation error"
        schema_message = _clip(f"Plan failed schema validation: {detail}", 1000)
        collector.add("schema_validation_error", schema_message)
        warnings.add(schema_message)
        issues, dropped = collector.finish()
        error_count = sum(1 for issue in issues if issue.severity == "error")
        warning_count = sum(1 for issue in issues if issue.severity == "warning")
        limitations = [
            "Geometric validity checks require a structurally valid plan and were not performed."
        ]
        invalid_notes = [
            "Schema validation failed; room, opening, and furniture geometry were not evaluated."
        ]
        if dropped:
            invalid_notes.append(
                f"{dropped} additional issue(s) were omitted after the first "
                f"{_ISSUE_CAPACITY} issues."
            )
        evidence.add(
            category="geometry",
            subject_ids=["plan"],
            metric="plan_geometry_valid",
            value=False,
            unit="boolean",
            method="Pydantic schema validation of the supplied plan.",
            limitations=limitations,
        )
        evidence.add(
            category="geometry",
            subject_ids=["plan"],
            metric="geometry_error_count",
            value=error_count,
            unit="count",
            method="Count of error-severity schema validation issues.",
            limitations=limitations,
        )
        evidence.add(
            category="geometry",
            subject_ids=["plan"],
            metric="geometry_warning_count",
            value=warning_count,
            unit="count",
            method="Count of warning-severity schema validation issues.",
            limitations=limitations,
        )
        calculation = CalculationDetails(
            tool=TOOL_VALIDATE_PLAN_GEOMETRY,
            method=(
                "Validate the supplied plan against the Pydantic schema; skip Shapely geometry "
                "checks when schema validation fails."
            ),
            inputs={"schema_valid": False, "issue_count": len(issues)},
            unsupported=True,
            limitations=limitations,
            notes=invalid_notes,
        )
        return PlanGeometryValidationResult(
            tool=TOOL_VALIDATE_PLAN_GEOMETRY,
            supported=False,
            warnings=warnings.as_list(),
            calculation=calculation,
            evidence=evidence.items,
            valid=False,
            plan_hash=context.plan_hash,
            issue_count=len(issues),
            error_count=error_count,
            warning_count=warning_count,
            issues=issues,
        )

    plan_obj = context.plan
    if plan_obj.project.north_angle_deg is None:
        collector.add(
            "missing_north_angle",
            f"Project '{plan_obj.project.id}' omits north_angle_deg; orientation-dependent "
            "conclusions must not assume north.",
            severity="warning",
            subject_ids=[plan_obj.project.id],
        )
    for level in plan_obj.levels:
        _validate_level(level, collector, units=plan_obj.project.units)

    issues, dropped = collector.finish()
    for issue in issues:
        if issue.severity == "warning":
            warnings.add(issue.message)
    error_count = sum(1 for issue in issues if issue.severity == "error")
    warning_count = sum(1 for issue in issues if issue.severity == "warning")
    valid = error_count == 0
    limitations = [
        "Validation covers schema consistency, room polygon validity and overlaps, opening "
        "attachment and fit on referenced walls, furniture containment, and missing orientation "
        "or optional dimensions; it does not judge design quality or code compliance."
    ]
    notes: list[str] = []
    if dropped:
        notes.append(
            f"{dropped} additional issue(s) were omitted after the first {_ISSUE_CAPACITY} issues."
        )
    if not issues:
        notes.append("No schema or geometry issues were detected.")

    subject_id = plan_obj.project.id
    validation_method = (
        "Deterministic Pydantic schema validation plus Shapely polygon, opening, and "
        "containment checks."
    )
    evidence.add(
        category="geometry",
        subject_ids=[subject_id],
        metric="plan_geometry_valid",
        value=valid,
        unit="boolean",
        method=validation_method,
        limitations=limitations,
    )
    evidence.add(
        category="geometry",
        subject_ids=[subject_id],
        metric="geometry_error_count",
        value=error_count,
        unit="count",
        method="Count of geometry validation issues with severity 'error'.",
        limitations=limitations,
    )
    evidence.add(
        category="geometry",
        subject_ids=[subject_id],
        metric="geometry_warning_count",
        value=warning_count,
        unit="count",
        method="Count of geometry validation issues with severity 'warning'.",
        limitations=limitations,
    )
    calculation = CalculationDetails(
        tool=TOOL_VALIDATE_PLAN_GEOMETRY,
        method=(
            "Validate the plan schema, construct Shapely room and footprint polygons, and check "
            "polygon validity, same-level room overlaps, opening attachment and width fit on "
            "referenced walls, furniture containment, and missing optional metadata."
        ),
        inputs={
            "schema_valid": True,
            "level_count": len(plan_obj.levels),
            "room_count": sum(len(level.rooms) for level in plan_obj.levels),
            "door_count": sum(len(level.doors) for level in plan_obj.levels),
            "window_count": sum(len(level.windows) for level in plan_obj.levels),
            "furniture_count": sum(len(level.furniture) for level in plan_obj.levels),
            "issue_count": len(issues),
            "error_count": error_count,
            "warning_count": warning_count,
        },
        unsupported=False,
        limitations=limitations,
        notes=notes,
    )
    return PlanGeometryValidationResult(
        tool=TOOL_VALIDATE_PLAN_GEOMETRY,
        warnings=warnings.as_list(),
        calculation=calculation,
        evidence=evidence.items,
        valid=valid,
        plan_hash=context.plan_hash,
        issue_count=len(issues),
        error_count=error_count,
        warning_count=warning_count,
        issues=issues,
    )


def _validate_level(
    level: ApartmentLevel,
    collector: _IssueCollector,
    *,
    units: str,
) -> None:
    """Append all schema-level geometry checks for one apartment level."""
    valid_room_polygons: dict[str, Any] = {}
    for room in level.rooms:
        room_poly = _to_polygon(room.polygon)
        if not _polygon_valid(room_poly):
            collector.add(
                "invalid_room_polygon",
                f"Room '{room.id}' has an invalid polygon: {_validity_reason(room_poly)}.",
                subject_ids=[room.id],
            )
            continue
        area = _polygon_area(room_poly)
        if not math.isfinite(area) or area <= 0:
            collector.add(
                "invalid_room_polygon",
                f"Room '{room.id}' must have a finite, positive area; measured {area}.",
                subject_ids=[room.id],
            )
            continue
        valid_room_polygons[room.id] = room_poly

    room_polygon_items = list(valid_room_polygons.items())
    for index, (first_id, first_poly) in enumerate(room_polygon_items):
        for second_id, second_poly in room_polygon_items[index + 1 :]:
            overlap_area = _polygon_area(first_poly.intersection(second_poly))
            if math.isfinite(overlap_area) and overlap_area > _AREA_EPSILON_MM2:
                collector.add(
                    "overlapping_rooms",
                    f"Rooms '{first_id}' and '{second_id}' overlap by "
                    f"{_format_number(overlap_area)} {units}^2.",
                    subject_ids=[first_id, second_id],
                )

    room_ids = {room.id for room in level.rooms}
    walls_by_id = {wall.id: wall for wall in level.walls}

    for door in level.doors:
        for connected_space in door.connects:
            if connected_space != "exterior" and connected_space not in room_ids:
                collector.add(
                    "door_connection_level_mismatch",
                    f"Door '{door.id}' connects to '{connected_space}', which is not a room on "
                    f"level '{level.id}'.",
                    subject_ids=[door.id, connected_space],
                )
        wall = walls_by_id.get(door.wall_id)
        if wall is None:
            collector.add(
                "door_wall_level_mismatch",
                f"Door '{door.id}' references wall '{door.wall_id}', which is not on level "
                f"'{level.id}'.",
                subject_ids=[door.id, door.wall_id],
            )
            continue
        _validate_opening_attachment(
            collector,
            kind="door",
            opening_id=door.id,
            wall=wall,
            position=door.position,
            width_mm=float(door.width_mm),
            units=units,
        )

    for window in level.windows:
        if window.room_id not in room_ids:
            collector.add(
                "window_room_level_mismatch",
                f"Window '{window.id}' references room '{window.room_id}', which is not on "
                f"level '{level.id}'.",
                subject_ids=[window.id, window.room_id],
            )
        wall = walls_by_id.get(window.wall_id)
        if wall is None:
            collector.add(
                "window_wall_level_mismatch",
                f"Window '{window.id}' references wall '{window.wall_id}', which is not on "
                f"level '{level.id}'.",
                subject_ids=[window.id, window.wall_id],
            )
        else:
            _validate_opening_attachment(
                collector,
                kind="window",
                opening_id=window.id,
                wall=wall,
                position=window.position,
                width_mm=float(window.width_mm),
                units=units,
            )
        missing_dimensions = _window_missing_dimensions(window)
        if missing_dimensions:
            collector.add(
                "incomplete_window_dimensions",
                f"Window '{window.id}' is missing {', '.join(missing_dimensions)}; window area, "
                "sill compliance, and daylight ratios are unsupported for this window.",
                severity="warning",
                subject_ids=[window.id, window.room_id],
            )

    for item in level.furniture:
        if item.required_clearance_mm is None:
            collector.add(
                "missing_required_clearance",
                f"Furniture '{item.id}' has no required_clearance_mm; clearance compliance "
                "cannot be evaluated.",
                severity="warning",
                subject_ids=[item.id],
            )
        if item.room_id not in room_ids:
            collector.add(
                "furniture_room_level_mismatch",
                f"Furniture '{item.id}' is assigned to room '{item.room_id}', which is not on "
                f"level '{level.id}'.",
                subject_ids=[item.id, item.room_id],
            )
            continue
        footprint = _to_polygon(item.footprint)
        if not _polygon_valid(footprint):
            collector.add(
                "invalid_furniture_footprint",
                f"Furniture '{item.id}' has an invalid footprint polygon: "
                f"{_validity_reason(footprint)}.",
                subject_ids=[item.id],
            )
            continue
        room_poly = valid_room_polygons.get(item.room_id)
        if room_poly is None:
            continue
        if not bool(room_poly.covers(footprint)):
            collector.add(
                "furniture_outside_room",
                f"Furniture '{item.id}' footprint is not fully contained within room "
                f"'{item.room_id}'.",
                subject_ids=[item.id, item.room_id],
            )


def _validate_opening_attachment(
    collector: _IssueCollector,
    *,
    kind: Literal["door", "window"],
    opening_id: str,
    wall: WallGeometry,
    position: Coordinate,
    width_mm: float,
    units: str,
) -> None:
    """Check that an opening lies on its wall and its full width fits on the segment."""
    wall_line = LineString(
        [
            (float(wall.start[0]), float(wall.start[1])),
            (float(wall.end[0]), float(wall.end[1])),
        ]
    )
    wall_length = float(wall_line.length)
    point = Point(float(position[0]), float(position[1]))
    offset = float(point.distance(wall_line))
    label = kind.capitalize()
    if not math.isfinite(offset) or offset > _ATTACHMENT_TOLERANCE_MM:
        collected = position
        collector.add(
            f"{kind}_not_on_wall",
            f"{label} '{opening_id}' position "
            f"[{_format_number(float(collected[0]))}, {_format_number(float(collected[1]))}] "
            f"{units} is {_format_number(offset)} {units} from referenced wall '{wall.id}' "
            f"(tolerance {_format_number(_ATTACHMENT_TOLERANCE_MM)} {units}).",
            subject_ids=[opening_id, wall.id],
        )
        return
    along_wall = float(wall_line.project(point))
    half_width = width_mm / 2.0
    if (
        along_wall - half_width < -_ATTACHMENT_TOLERANCE_MM
        or (wall_length - along_wall) - half_width < -_ATTACHMENT_TOLERANCE_MM
    ):
        collector.add(
            f"{kind}_exceeds_wall",
            f"{label} '{opening_id}' width {_format_number(width_mm)} {units} does not fit on "
            f"wall '{wall.id}' of length {_format_number(wall_length)} {units} when centered at "
            "the declared position.",
            subject_ids=[opening_id, wall.id],
        )


def _load_plan(plan: ApartmentPlan | Mapping[str, Any]) -> _PlanContext:
    """Validate a mapping into a plan, preserving a concise schema error on failure."""
    if isinstance(plan, ApartmentPlan):
        plan_hash = compute_plan_hash(plan)
        return _PlanContext(
            plan=plan,
            plan_hash=plan_hash,
            evidence_builder=EvidenceBuilder(plan_hash),
        )
    try:
        parsed = ApartmentPlan.model_validate(dict(plan))
    except ValidationError as exc:
        plan_hash = compute_plan_hash(plan)
        return _PlanContext(
            plan=None,
            plan_hash=plan_hash,
            evidence_builder=EvidenceBuilder(plan_hash),
            validation_error=_format_validation_error(exc),
        )
    plan_hash = compute_plan_hash(parsed)
    return _PlanContext(
        plan=parsed,
        plan_hash=plan_hash,
        evidence_builder=EvidenceBuilder(plan_hash),
    )


def _failure_calculation(
    tool: str,
    method: str,
    *,
    inputs: dict[str, Any] | None = None,
    limitations: list[str] | None = None,
    notes: list[str] | None = None,
) -> CalculationDetails:
    """Build a calculation envelope for a tool call that could not be completed."""
    return CalculationDetails(
        tool=tool,
        method=_clip(method, 1000),
        inputs=inputs or {},
        assumptions=[],
        unsupported=True,
        limitations=limitations
        or [
            "The requested calculation is unavailable because required plan data is missing "
            "or invalid."
        ],
        notes=notes or [],
    )


def _schema_validation_warning(context: _PlanContext) -> str:
    """Return a bounded warning describing why plan schema validation failed."""
    detail = context.validation_error or "unknown validation error"
    return _clip(f"Plan failed schema validation: {detail}", 1000)


def _format_validation_error(exc: ValidationError) -> str:
    """Format Pydantic errors without echoing raw plan input values."""
    errors = exc.errors(include_url=False, include_context=False, include_input=False)
    parts: list[str] = []
    for error in errors[:5]:
        location = ".".join(str(part) for part in error["loc"])
        message = str(error["msg"])
        parts.append(f"{location}: {message}" if location else message)
    suffix = f" (+{len(errors) - 5} more error(s))" if len(errors) > 5 else ""
    return _clip("; ".join(parts) + suffix, 1000)


def _format_number(value: float) -> str:
    """Format a numeric measurement without noisy trailing zeros."""
    if not math.isfinite(value):
        return str(value)
    cleaned = _clean_metric(value)
    if cleaned.is_integer():
        return str(int(cleaned))
    return f"{cleaned:g}"


def _clip(text: str, max_length: int) -> str:
    """Trim text to a maximum length while preserving a readable suffix."""
    stripped = text.strip()
    if len(stripped) <= max_length:
        return stripped
    return f"{stripped[: max_length - 3].rstrip()}..."


def _clean_metric(value: float) -> float:
    """Round a metric to nanometre precision and normalize negative zero."""
    rounded = round(float(value), _METRIC_PRECISION)
    return 0.0 if rounded == 0 else rounded


def _measurement(
    value: float,
    unit: str,
    *,
    basis: MeasurementBasis = "measured",
) -> Measurement:
    """Create a measured value with an explicit unit."""
    return Measurement(value=_clean_metric(value), unit=unit, basis=basis)


def _to_polygon(points: Sequence[Coordinate]) -> Any:
    """Build a Shapely polygon from unclosed Pydantic coordinate pairs."""
    return Polygon([(float(point[0]), float(point[1])) for point in points])


def _polygon_valid(poly: Any) -> bool:
    """Return whether a Shapely polygon is topologically valid."""
    return bool(poly.is_valid)


def _polygon_area(poly: Any) -> float:
    """Return a Shapely geometry's planar area as a float."""
    return float(poly.area)


def _polygon_bounds(poly: Any) -> tuple[float, float, float, float]:
    """Return a Shapely geometry's bounding box as four floats."""
    bounds = poly.bounds
    return (
        float(bounds[0]),
        float(bounds[1]),
        float(bounds[2]),
        float(bounds[3]),
    )


def _validity_reason(poly: Any) -> str:
    """Return a concise Shapely validity diagnosis."""
    return _clip(str(shapely.is_valid_reason(poly)), 300)


def _intersection_length(first_poly: Any, second_poly: Any) -> float:
    """Return the length of the shared boundary between two valid polygons."""
    return float(first_poly.boundary.intersection(second_poly.boundary).length)


def _find_room(
    plan: ApartmentPlan,
    room_id: str,
) -> tuple[RoomGeometry, ApartmentLevel] | None:
    """Locate one room and its owning level by stable identifier."""
    for level in plan.levels:
        for room in level.rooms:
            if room.id == room_id:
                return room, level
    return None


def _rooms_by_id(plan: ApartmentPlan) -> dict[str, RoomGeometry]:
    """Index every room in the plan by identifier."""
    return {room.id: room for level in plan.levels for room in level.rooms}


def _find_furniture(
    plan: ApartmentPlan,
    furniture_id: str,
) -> tuple[FurnitureObject, ApartmentLevel] | None:
    """Locate one furniture object and its owning level by stable identifier."""
    for level in plan.levels:
        for item in level.furniture:
            if item.id == furniture_id:
                return item, level
    return None


def _window_missing_dimensions(window: WindowGeometry) -> list[str]:
    """Return the names of optional window dimensions omitted from the plan."""
    missing: list[str] = []
    if window.height_mm is None:
        missing.append("height_mm")
    if window.sill_height_mm is None:
        missing.append("sill_height_mm")
    return missing


def _north_angle_measurement(plan: ApartmentPlan) -> Measurement | None:
    """Return the supplied north angle without substituting an assumed orientation."""
    angle = plan.project.north_angle_deg
    if angle is None:
        return None
    return _measurement(angle, "deg")


def _add_evidence_limit_notice(
    evidence: _EvidenceLog,
    warnings: _WarningLog,
    limitations: list[str],
) -> None:
    """Record an explicit limitation when evidence output exceeds the result cap."""
    if evidence.dropped == 0:
        return
    warnings.add(
        f"Evidence output was limited to {_MAX_EVIDENCE} records; {evidence.dropped} additional "
        "record(s) were omitted."
    )
    limitations.append(
        f"Evidence output is capped at {_MAX_EVIDENCE} records per tool result; additional "
        "evidence was omitted."
    )

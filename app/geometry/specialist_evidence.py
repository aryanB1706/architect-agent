"""Deterministic, category-scoped evidence collected for specialist agents."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from app.geometry.evidence_builder import EvidenceBuilder, compute_plan_hash
from app.geometry.tools import (
    calculate_furniture_clearance,
    calculate_room_area,
    get_adjacent_rooms,
    get_room_connections,
    get_room_dimensions,
    get_window_information,
)
from app.schemas.evidence import Evidence, EvidenceCategory
from app.schemas.geometry import BaseGeometryResult, RoomConnectionInfo, WindowInfo
from app.schemas.plan import ApartmentPlan

PlanInput = ApartmentPlan | Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class SpecialistEvidenceBundle:
    """Category-scoped deterministic evidence and context for one specialist."""

    category: EvidenceCategory
    plan_hash: str
    evidence: tuple[Evidence, ...]
    context: dict[str, Any]
    warnings: tuple[str, ...]


def collect_circulation_evidence(plan: PlanInput) -> SpecialistEvidenceBundle:
    """Collect declared door widths, connection counts, and access context."""
    category: EvidenceCategory = "circulation"
    plan_obj, plan_hash, context, warnings = _prepare_plan(plan, category)
    if plan_obj is None:
        return _bundle(category, plan_hash, [], context, warnings)

    builder = EvidenceBuilder(plan_hash)
    evidence: list[Evidence] = []
    rooms_context: list[dict[str, Any]] = []
    declared_doors: dict[str, dict[str, Any]] = {}

    for level in plan_obj.levels:
        for room in level.rooms:
            result = get_room_connections(plan_obj, room.id)
            _collect_tool_messages(warnings, result)
            if not result.supported:
                rooms_context.append(
                    {
                        "room_id": room.id,
                        "room_name": room.name,
                        "room_type": room.type,
                        "supported": False,
                    }
                )
                continue

            evidence.extend(item for item in result.evidence if item.category == category)
            connections = result.connections
            _add_evidence(
                evidence,
                builder,
                category=category,
                subject_ids=[room.id],
                metric="room_connection_count",
                value=float(len(connections)),
                unit="count",
                method=("Count of supplied door records whose connects field includes the room."),
                limitations=[
                    "Absence of a declared door does not prove that the room has no access.",
                    "Only declared doors are counted; open passages without door records "
                    "are ignored.",
                ],
            )
            if connections:
                narrowest = min(connections, key=lambda item: item.width.value)
                _add_evidence(
                    evidence,
                    builder,
                    category=category,
                    subject_ids=[room.id],
                    metric="room_min_door_width",
                    value=narrowest.width.value,
                    unit=narrowest.width.unit,
                    method=(
                        "Minimum width among supplied door records connecting the room to "
                        "another space; this is not a clear route-width measurement."
                    ),
                    limitations=[
                        "Only declared door widths are compared; door swings, thresholds, and "
                        "clear corridor widths are not modeled."
                    ],
                )
            rooms_context.append(
                {
                    "room_id": room.id,
                    "room_name": room.name,
                    "room_type": room.type,
                    "connection_count": len(connections),
                    "connections": [
                        {
                            "door_id": item.door_id,
                            "door_type": item.door_type,
                            "other_space_id": item.other_space_id,
                            "other_space_name": item.other_room_name,
                            "width_mm": item.width.value,
                        }
                        for item in connections
                    ],
                }
            )
            for item in connections:
                declared_doors.setdefault(
                    item.door_id,
                    {
                        "door_id": item.door_id,
                        "door_type": item.door_type,
                        "connects": list(item.connects),
                        "width_mm": item.width.value,
                    },
                )

    context = {
        **context,
        "rooms": rooms_context,
        "declared_doors": list(declared_doors.values()),
    }
    return _bundle(category, plan_hash, evidence, context, warnings)


def collect_daylight_evidence(plan: PlanInput) -> SpecialistEvidenceBundle:
    """Collect declared windows, orientation, room geometry, and supported ratios."""
    category: EvidenceCategory = "daylight"
    plan_obj, plan_hash, context, warnings = _prepare_plan(plan, category)
    if plan_obj is None:
        return _bundle(category, plan_hash, [], context, warnings)

    builder = EvidenceBuilder(plan_hash)
    evidence: list[Evidence] = []
    windows_result = get_window_information(plan_obj)
    _collect_tool_messages(warnings, windows_result)

    if windows_result.supported:
        evidence.extend(item for item in windows_result.evidence if item.category == category)
        if windows_result.north_angle is not None:
            _add_evidence(
                evidence,
                builder,
                category=category,
                subject_ids=[plan_obj.project.id],
                metric="north_angle",
                value=windows_result.north_angle.value,
                unit="deg",
                method=(
                    "Project metadata north_angle_deg reported by get_window_information; "
                    "no north direction is assumed."
                ),
                limitations=[
                    "North angle is supplied metadata; true-north alignment and compass "
                    "conversion are not verified."
                ],
            )
        for window in windows_result.windows:
            subjects = [window.room_id, window.window_id]
            _add_evidence(
                evidence,
                builder,
                category=category,
                subject_ids=subjects,
                metric="window_height_available",
                value=window.height is not None,
                unit="boolean",
                method=(
                    "Presence of height_mm in the declared window record; missing heights "
                    "are never estimated."
                ),
                limitations=[
                    "A missing height prevents window area, window-to-floor ratio, and "
                    "daylight performance checks for this window."
                ],
            )
            _add_evidence(
                evidence,
                builder,
                category=category,
                subject_ids=subjects,
                metric="window_sill_height_available",
                value=window.sill_height is not None,
                unit="boolean",
                method=(
                    "Presence of sill_height_mm in the declared window record; missing sill "
                    "heights are never estimated."
                ),
                limitations=[
                    "A missing sill height prevents sill compliance and sill-height checks "
                    "for this window."
                ],
            )

    room_context: list[dict[str, Any]] = []
    area_by_room: dict[str, float] = {}
    for level in plan_obj.levels:
        for room in level.rooms:
            dimensions = get_room_dimensions(plan_obj, room.id)
            area = calculate_room_area(plan_obj, room.id)
            _collect_tool_messages(warnings, dimensions)
            _collect_tool_messages(warnings, area)

            width_mm: float | None = None
            depth_mm: float | None = None
            floor_area_mm2: float | None = None
            if (
                dimensions.supported
                and dimensions.width is not None
                and dimensions.depth is not None
            ):
                width_mm = dimensions.width.value
                depth_mm = dimensions.depth.value
                _add_evidence(
                    evidence,
                    builder,
                    category=category,
                    subject_ids=[room.id],
                    metric="room_width",
                    value=width_mm,
                    unit=dimensions.width.unit,
                    method=(
                        "Room width from deterministic get_room_dimensions; reused as a "
                        "daylight context proxy."
                    ),
                    limitations=[
                        "Axis-aligned bounding box width does not model irregular room shape."
                    ],
                )
                _add_evidence(
                    evidence,
                    builder,
                    category=category,
                    subject_ids=[room.id],
                    metric="room_depth",
                    value=depth_mm,
                    unit=dimensions.depth.unit,
                    method=(
                        "Room depth from deterministic get_room_dimensions; reused as a "
                        "daylight context proxy."
                    ),
                    limitations=[
                        "Axis-aligned bounding box depth is not true daylight path depth."
                    ],
                )
            if area.supported and area.area is not None:
                floor_area_mm2 = area.area.value
                area_by_room[room.id] = floor_area_mm2
                _add_evidence(
                    evidence,
                    builder,
                    category=category,
                    subject_ids=[room.id],
                    metric="room_floor_area",
                    value=floor_area_mm2,
                    unit=area.area.unit,
                    method=(
                        "Room floor area from deterministic calculate_room_area; reused as a "
                        "daylight proxy denominator."
                    ),
                    limitations=[
                        "Floor area is a proxy denominator and does not by itself establish "
                        "daylight performance."
                    ],
                )
            room_context.append(
                {
                    "room_id": room.id,
                    "room_name": room.name,
                    "room_type": room.type,
                    "width_mm": width_mm,
                    "depth_mm": depth_mm,
                    "floor_area_mm2": floor_area_mm2,
                }
            )

    if windows_result.supported:
        for level in plan_obj.levels:
            for room in level.rooms:
                room_windows = [
                    window for window in windows_result.windows if window.room_id == room.id
                ]
                if not room_windows:
                    _add_evidence(
                        evidence,
                        builder,
                        category=category,
                        subject_ids=[room.id],
                        metric="window_to_floor_area_ratio_status",
                        value="unsupported_no_declared_windows",
                        unit="status",
                        method=(
                            "Ratio status for a room with no windows declared in the plan; "
                            "no window location is inferred."
                        ),
                        limitations=["No declared windows does not prove the room has no windows."],
                    )
                    warnings.append(
                        f"Window-to-floor area ratio is unsupported for room '{room.id}' "
                        "because no windows are declared in the plan; no window was inferred."
                    )
                    continue

                missing_height_ids = [
                    window.window_id for window in room_windows if window.height is None
                ]
                if missing_height_ids:
                    _add_evidence(
                        evidence,
                        builder,
                        category=category,
                        subject_ids=[room.id, *missing_height_ids],
                        metric="window_to_floor_area_ratio_status",
                        value="unsupported_missing_window_height",
                        unit="status",
                        method=(
                            "Ratio status for declared windows missing height_mm; no window "
                            "area or ratio is estimated."
                        ),
                        limitations=[
                            "Window area and window-to-floor ratio require height_mm for "
                            "every included window."
                        ],
                    )
                    warnings.append(
                        f"Window-to-floor area ratio is unsupported for room '{room.id}' "
                        "because height_mm is missing for: "
                        f"{', '.join(missing_height_ids)}; no ratio was estimated."
                    )
                    continue

                room_area = area_by_room.get(room.id)
                if room_area is None or room_area <= 0:
                    _add_evidence(
                        evidence,
                        builder,
                        category=category,
                        subject_ids=[room.id],
                        metric="window_to_floor_area_ratio_status",
                        value="unsupported_missing_room_area",
                        unit="status",
                        method=("Ratio status for a room without a supported positive floor area."),
                        limitations=["A positive measured room floor area is required."],
                    )
                    warnings.append(
                        f"Window-to-floor area ratio is unsupported for room '{room.id}' "
                        "because a supported floor area is unavailable."
                    )
                    continue

                total_window_area = 0.0
                for window in room_windows:
                    if window.height is None:
                        continue
                    total_window_area += window.width.value * window.height.value
                _add_evidence(
                    evidence,
                    builder,
                    category=category,
                    subject_ids=[room.id, *[window.window_id for window in room_windows]],
                    metric="window_to_floor_area_ratio",
                    value=total_window_area / room_area,
                    unit="ratio",
                    method=(
                        "Sum of declared window width_mm * height_mm divided by room floor "
                        "area from deterministic geometry tools."
                    ),
                    limitations=[
                        "Proxy only; does not model external obstructions, glazing, sky "
                        "exposure, or daylight factor.",
                        "Window dimensions are read from supplied records; missing data is "
                        "never estimated.",
                    ],
                )

    window_context = [
        {
            "window_id": window.window_id,
            "room_id": window.room_id,
            "room_name": window.room_name,
            "wall_id": window.wall_id,
            "width_mm": window.width.value,
            "height_mm": window.height.value if window.height is not None else None,
            "sill_height_mm": (
                window.sill_height.value if window.sill_height is not None else None
            ),
            "orientation_deg": window.orientation.value,
            "missing_dimensions": window.missing_dimensions,
        }
        for window in windows_result.windows
    ]
    context = {
        **context,
        "rooms": room_context,
        "windows": window_context,
        "north_angle_deg": plan_obj.project.north_angle_deg,
    }
    return _bundle(category, plan_hash, evidence, context, warnings)


def collect_privacy_evidence(plan: PlanInput) -> SpecialistEvidenceBundle:
    """Collect room adjacency, direct doors, and declared window relationships."""
    category: EvidenceCategory = "privacy"
    plan_obj, plan_hash, context, warnings = _prepare_plan(plan, category)
    if plan_obj is None:
        return _bundle(category, plan_hash, [], context, warnings)

    builder = EvidenceBuilder(plan_hash)
    evidence: list[Evidence] = []
    adjacency_pairs: dict[tuple[str, str], dict[str, Any]] = {}
    seen_doors: dict[str, RoomConnectionInfo] = {}
    windows_result = get_window_information(plan_obj)
    _collect_tool_messages(warnings, windows_result)

    for level in plan_obj.levels:
        for room in level.rooms:
            adjacency = get_adjacent_rooms(plan_obj, room.id)
            connections = get_room_connections(plan_obj, room.id)
            _collect_tool_messages(warnings, adjacency)
            _collect_tool_messages(warnings, connections)

            if adjacency.supported:
                for adjacent_item in adjacency.adjacent_rooms:
                    pair = _room_pair(room.id, adjacent_item.room_id)
                    if pair in adjacency_pairs:
                        continue
                    length = adjacent_item.shared_boundary_length.value
                    adjacency_pairs[pair] = {
                        "room_a": pair[0],
                        "room_b": pair[1],
                        "shared_boundary_length_mm": length,
                        "shared_boundary_unit": adjacent_item.shared_boundary_length.unit,
                    }
                    _add_evidence(
                        evidence,
                        builder,
                        category=category,
                        subject_ids=[pair[0], pair[1]],
                        metric="shared_boundary_length",
                        value=length,
                        unit=adjacent_item.shared_boundary_length.unit,
                        method=(
                            "Shapely length of the intersection between same-level room "
                            "polygon boundaries via get_adjacent_rooms."
                        ),
                        limitations=[
                            "Shared boundary length does not model wall openings, glazing, "
                            "sightlines, or visual permeability."
                        ],
                    )
            if connections.supported:
                for connection in connections.connections:
                    seen_doors.setdefault(connection.door_id, connection)

    for door in seen_doors.values():
        subjects = [*door.connects, door.door_id]
        _add_evidence(
            evidence,
            builder,
            category=category,
            subject_ids=subjects,
            metric="direct_door_connection",
            value=True,
            unit="boolean",
            method=(
                "Door record explicitly lists the connected spaces via supplied connects data."
            ),
            limitations=[
                "Door opening state, door swings, glazing, and actual sightlines are not modeled."
            ],
        )
        _add_evidence(
            evidence,
            builder,
            category=category,
            subject_ids=subjects,
            metric="door_width",
            value=door.width.value,
            unit=door.width.unit,
            method="Door width read from the supplied door record via get_room_connections.",
            limitations=[
                "Door width does not establish visual privacy; sightlines are not modeled."
            ],
        )

    privacy_windows: list[dict[str, Any]] = []
    if windows_result.supported:
        for window in windows_result.windows:
            subjects = [window.room_id, window.window_id]
            _add_evidence(
                evidence,
                builder,
                category=category,
                subject_ids=subjects,
                metric="window_orientation",
                value=window.orientation.value,
                unit="deg",
                method=(
                    "Window orientation_deg reported by get_window_information; cardinal "
                    "direction is not inferred."
                ),
                limitations=[
                    "Orientation does not establish visual exposure; no exterior overlook or "
                    "sightline model is available."
                ],
            )
            _add_evidence(
                evidence,
                builder,
                category=category,
                subject_ids=subjects,
                metric="window_width",
                value=window.width.value,
                unit=window.width.unit,
                method=(
                    "Window width read from the supplied window record via get_window_information."
                ),
                limitations=[
                    "Window width does not establish visual exposure; glazing, blinds, and "
                    "external obstructions are not modeled."
                ],
            )
            privacy_windows.append(_window_context_item(window))

    warnings.append(
        "Visual privacy is evaluated only from room adjacency, declared doors, and "
        "declared windows; sightlines, glazing, blinds, door swings, and exterior "
        "overlooking are not modeled."
    )
    context = {
        **context,
        "shared_boundaries": list(adjacency_pairs.values()),
        "declared_doors": [
            {
                "door_id": door.door_id,
                "door_type": door.door_type,
                "connects": list(door.connects),
                "width_mm": door.width.value,
            }
            for door in seen_doors.values()
        ],
        "windows": privacy_windows,
    }
    return _bundle(category, plan_hash, evidence, context, warnings)


def collect_furniture_clearance_evidence(plan: PlanInput) -> SpecialistEvidenceBundle:
    """Collect deterministic furniture containment and clearance checks."""
    category: EvidenceCategory = "furniture_clearances"
    plan_obj, plan_hash, context, warnings = _prepare_plan(plan, category)
    if plan_obj is None:
        return _bundle(category, plan_hash, [], context, warnings)

    evidence: list[Evidence] = []
    furniture_context: list[dict[str, Any]] = []
    for level in plan_obj.levels:
        for item in level.furniture:
            result = calculate_furniture_clearance(plan_obj, item.id)
            _collect_tool_messages(warnings, result)
            evidence.extend(item_evidence for item_evidence in result.evidence)
            furniture_context.append(
                {
                    "furniture_id": item.id,
                    "furniture_type": item.type,
                    "room_id": item.room_id,
                    "required_clearance_mm": (
                        float(item.required_clearance_mm)
                        if item.required_clearance_mm is not None
                        else None
                    ),
                    "available_clearance_mm": (
                        result.available_clearance.value
                        if result.available_clearance is not None
                        else None
                    ),
                    "within_room": result.within_room,
                    "compliance_status": result.compliance_status,
                }
            )
    warnings.append(
        "Door swing geometry, other furniture, and clear circulation routes are not "
        "modeled; do not claim door-swing or multi-object conflicts as verified."
    )
    context = {**context, "furniture": furniture_context}
    return _bundle(category, plan_hash, evidence, context, warnings)


def collect_adjacency_evidence(plan: PlanInput) -> SpecialistEvidenceBundle:
    """Collect adjacency measurements, direct doors, and requirement checks."""
    category: EvidenceCategory = "adjacency"
    plan_obj, plan_hash, context, warnings = _prepare_plan(plan, category)
    if plan_obj is None:
        return _bundle(category, plan_hash, [], context, warnings)

    builder = EvidenceBuilder(plan_hash)
    evidence: list[Evidence] = []
    adjacency_pairs: dict[tuple[str, str], float] = {}
    seen_doors: dict[str, RoomConnectionInfo] = {}
    room_ids: set[str] = set()

    for level in plan_obj.levels:
        for room in level.rooms:
            room_ids.add(room.id)
            adjacency = get_adjacent_rooms(plan_obj, room.id)
            connections = get_room_connections(plan_obj, room.id)
            _collect_tool_messages(warnings, adjacency)
            _collect_tool_messages(warnings, connections)

            if adjacency.supported:
                for adjacent_item in adjacency.adjacent_rooms:
                    pair = _room_pair(room.id, adjacent_item.room_id)
                    if pair in adjacency_pairs:
                        continue
                    length = adjacent_item.shared_boundary_length.value
                    adjacency_pairs[pair] = length
                    _add_evidence(
                        evidence,
                        builder,
                        category=category,
                        subject_ids=[pair[0], pair[1]],
                        metric="shared_boundary_length",
                        value=length,
                        unit=adjacent_item.shared_boundary_length.unit,
                        method=(
                            "Shapely length of the intersection between same-level room "
                            "polygon boundaries via get_adjacent_rooms."
                        ),
                        limitations=[
                            "Adjacency requires a positive-length shared polygon boundary; "
                            "point contact, wall thickness, and openings are ignored."
                        ],
                    )
            if connections.supported:
                for connection in connections.connections:
                    seen_doors.setdefault(connection.door_id, connection)

    direct_room_pairs: set[tuple[str, str]] = set()
    for door in seen_doors.values():
        subjects = [*door.connects, door.door_id]
        _add_evidence(
            evidence,
            builder,
            category=category,
            subject_ids=subjects,
            metric="direct_door_connection",
            value=True,
            unit="boolean",
            method=(
                "Door record explicitly lists the connected spaces via supplied connects data."
            ),
            limitations=[
                "Declared doors are the only access evidence; openings without door records, "
                "door swings, and opening state are not modeled."
            ],
        )
        door_pair = _connects_pair(door.connects, room_ids)
        if door_pair is not None:
            direct_room_pairs.add(door_pair)

    requirements_context: list[dict[str, Any]] = []
    for requirement in plan_obj.adjacency_requirements:
        pair = _room_pair(requirement.room_a, requirement.room_b)
        is_adjacent = pair in adjacency_pairs
        has_direct_access = pair in direct_room_pairs
        if requirement.relation == "required":
            status = "satisfied" if is_adjacent else "violated"
        else:
            status = "violated" if has_direct_access else "satisfied"

        subjects = [requirement.id, requirement.room_a, requirement.room_b]
        shared_length = adjacency_pairs.get(pair)
        _add_evidence(
            evidence,
            builder,
            category=category,
            subject_ids=subjects,
            metric="adjacency_requirement_adjacent",
            value=is_adjacent,
            unit="boolean",
            method=(
                "Requirement rooms share a positive-length same-level boundary according to "
                "get_adjacent_rooms."
            ),
            limitations=[
                "Adjacency is based on room polygon boundaries, not wall thickness or "
                "accessibility."
            ],
        )
        _add_evidence(
            evidence,
            builder,
            category=category,
            subject_ids=subjects,
            metric="adjacency_requirement_direct_access",
            value=has_direct_access,
            unit="boolean",
            method=(
                "A supplied door record directly connects the requirement rooms according to "
                "get_room_connections."
            ),
            limitations=[
                "Only declared doors count as direct access; open passages without door "
                "records are not detected."
            ],
        )
        _add_evidence(
            evidence,
            builder,
            category=category,
            subject_ids=subjects,
            metric="adjacency_requirement_status",
            value=status,
            unit="status",
            method=(
                "Required relations need a shared boundary; prohibited_direct_access "
                "relations fail when a supplied door directly connects the rooms."
            ),
            limitations=[
                "Status is limited to supplied shared boundaries and declared doors; room "
                "distances, door swings, and door opening state are not modeled."
            ],
        )
        requirements_context.append(
            {
                "requirement_id": requirement.id,
                "room_a": requirement.room_a,
                "room_b": requirement.room_b,
                "relation": requirement.relation,
                "priority": requirement.priority,
                "source": requirement.source,
                "adjacent": is_adjacent,
                "direct_access": has_direct_access,
                "shared_boundary_length_mm": shared_length,
                "status": status,
            }
        )

    warnings.append(
        "Room-to-room distances are not computed; do not claim excessive travel distance "
        "without deterministic distance evidence."
    )
    context = {
        **context,
        "adjacent_room_pairs": [
            {
                "room_a": pair[0],
                "room_b": pair[1],
                "shared_boundary_length_mm": length,
            }
            for pair, length in adjacency_pairs.items()
        ],
        "declared_doors": [
            {
                "door_id": door.door_id,
                "door_type": door.door_type,
                "connects": list(door.connects),
                "width_mm": door.width.value,
            }
            for door in seen_doors.values()
        ],
        "adjacency_requirements": requirements_context,
    }
    return _bundle(category, plan_hash, evidence, context, warnings)


def _prepare_plan(
    plan: PlanInput,
    category: EvidenceCategory,
) -> tuple[ApartmentPlan | None, str, dict[str, Any], list[str]]:
    """Validate the plan and build context shared by all specialist evidence bundles."""
    plan_hash = compute_plan_hash(plan)
    plan_obj: ApartmentPlan | None
    if isinstance(plan, ApartmentPlan):
        plan_obj = plan
    else:
        try:
            plan_obj = ApartmentPlan.model_validate(dict(plan))
        except ValidationError:
            plan_obj = None

    if plan_obj is None:
        context: dict[str, Any] = {"plan_valid": False, "category": category}
        return (
            None,
            plan_hash,
            context,
            [f"Plan schema validation failed; {category} evidence was not collected."],
        )

    context = {
        "plan_valid": True,
        "project": {
            "id": plan_obj.project.id,
            "name": plan_obj.project.name,
            "units": plan_obj.project.units,
            "north_angle_deg": plan_obj.project.north_angle_deg,
        },
        "rooms": [
            {
                "room_id": room.id,
                "room_name": room.name,
                "room_type": room.type,
                "level_id": level.id,
            }
            for level in plan_obj.levels
            for room in level.rooms
        ],
        "supplied_constraints": [item.model_dump(mode="json") for item in plan_obj.constraints],
        "supplied_adjacency_requirements": [
            item.model_dump(mode="json") for item in plan_obj.adjacency_requirements
        ],
    }
    return plan_obj, plan_hash, context, []


def _collect_tool_messages(warnings: list[str], result: BaseGeometryResult) -> None:
    """Copy warnings, notes, and unsupported-calculation notices from one tool result."""
    warnings.extend(result.warnings)
    warnings.extend(result.calculation.notes)
    if not result.supported:
        warnings.append(f"Tool '{result.tool}' did not produce supported output.")
    elif result.calculation.unsupported:
        for limitation in result.calculation.limitations:
            if "unsupported" in limitation.lower():
                warnings.append(f"{result.tool}: {limitation}")


def _add_evidence(
    evidence: list[Evidence],
    builder: EvidenceBuilder,
    *,
    category: EvidenceCategory,
    subject_ids: Sequence[str],
    metric: str,
    value: float | bool | str,
    unit: str,
    method: str,
    limitations: Sequence[str] = (),
) -> None:
    """Append one deterministic evidence record built from tool-derived values."""
    evidence.append(
        builder.build(
            category=category,
            subject_ids=subject_ids,
            metric=metric,
            value=value,
            unit=unit,
            method=method,
            limitations=limitations,
        )
    )


def _room_pair(first: str, second: str) -> tuple[str, str]:
    """Return a deterministic unordered room pair key."""
    return (first, second) if first <= second else (second, first)


def _connects_pair(
    connects: Sequence[str],
    room_ids: set[str],
) -> tuple[str, str] | None:
    """Return a room pair when a door connects two rooms rather than a room and exterior."""
    if len(connects) != 2 or any(space not in room_ids for space in connects):
        return None
    first, second = connects
    return _room_pair(first, second)


def _window_context_item(window: WindowInfo) -> dict[str, Any]:
    """Serialize one declared window for the LLM prompt context."""
    return {
        "window_id": window.window_id,
        "room_id": window.room_id,
        "room_name": window.room_name,
        "wall_id": window.wall_id,
        "width_mm": window.width.value,
        "height_mm": window.height.value if window.height is not None else None,
        "sill_height_mm": window.sill_height.value if window.sill_height is not None else None,
        "orientation_deg": window.orientation.value,
        "missing_dimensions": window.missing_dimensions,
    }


def _bundle(
    category: EvidenceCategory,
    plan_hash: str,
    evidence: Iterable[Evidence],
    context: dict[str, Any],
    warnings: Iterable[str],
) -> SpecialistEvidenceBundle:
    """De-duplicate evidence and warnings while preserving deterministic order."""
    unique_evidence: list[Evidence] = []
    seen_ids: set[str] = set()
    for item in evidence:
        if item.id in seen_ids:
            continue
        seen_ids.add(item.id)
        unique_evidence.append(item)

    unique_warnings: list[str] = []
    seen_warnings: set[str] = set()
    for warning in warnings:
        stripped = warning.strip()
        if not stripped or stripped in seen_warnings:
            continue
        seen_warnings.add(stripped)
        unique_warnings.append(stripped)

    return SpecialistEvidenceBundle(
        category=category,
        plan_hash=plan_hash,
        evidence=tuple(unique_evidence),
        context=context,
        warnings=tuple(unique_warnings),
    )

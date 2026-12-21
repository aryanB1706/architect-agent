"""Uncertainty Detection Agent over brief, constraints, and available plan data."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import structlog
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import ValidationError

from app.agents.llm import LLMGateway
from app.agents.prompts.uncertainty import (
    UNCERTAINTY_PROMPT_VERSION,
    build_uncertainty_prompt,
)
from app.core.errors import LLMConfigurationError, LLMError
from app.schemas.brief import UNKNOWN, StructuredBrief
from app.schemas.plan import (
    AdjacencyRequirement,
    ApartmentConstraint,
    ApartmentConstraints,
    ApartmentPlan,
)
from app.schemas.uncertainty import (
    Uncertainty,
    UncertaintyDraft,
    UncertaintyExtraction,
    UncertaintyImpact,
    UncertaintyReport,
    UncertaintyType,
)

logger = structlog.get_logger(__name__)

_IMPACT_ORDER: dict[UncertaintyImpact, int] = {
    "critical": 0,
    "high": 1,
    "medium": 2,
    "low": 3,
}

_UNRELIABLE_SCALE_TERMS: tuple[str, ...] = (
    "unreliable",
    "not reliable",
    "approximate",
    "approx",
    "unknown",
    "not to scale",
    "n/a",
    "unverified",
    "estimated",
    "unclear",
    "assumed",
    "uncertain",
    "may be",
)

_WORK_FROM_HOME_TERMS: tuple[str, ...] = (
    "work from home",
    "working from home",
    "work-from-home",
    "remote work",
    "home office",
    "study",
    "office",
)

_GUEST_TERMS: tuple[str, ...] = (
    "host parents",
    "host guests",
    "hosting",
    "guest accommodation",
    "guest room",
    "guests",
    "visitors",
    "stay over",
    "overnight",
)

_OPEN_LIVING_PATTERN = re.compile(
    r"\bopen\b.{0,30}\bliving\b|\bliving\b.{0,30}\bopen\b|\bopen[- ]plan\b|\bopen concept\b"
)
_OPEN_KITCHEN_LIVING_PATTERN = re.compile(
    r"\bopen\b.{0,30}\bkitchen\b.{0,40}\bliving\b"
    r"|\bkitchen\b.{0,30}\bopen\b.{0,40}\bliving\b"
    r"|\bliving\b.{0,30}\bopen\b.{0,40}\bkitchen\b"
)
_PRIVATE_KITCHEN_TERMS: tuple[str, ...] = (
    "kitchen privacy",
    "private kitchen",
    "enclosed kitchen",
    "separate kitchen",
    "closed kitchen",
    "kitchen should be private",
)

_ROOM_STOPWORDS = frozenset({"room", "the", "a", "an", "and", "or"})
_ROOM_ALIASES: dict[str, str] = {
    "bath": "bathroom",
    "lounge": "living",
    "livingroom": "living",
}
_SEAT_WORDS: dict[str, int] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}
_SEAT_COUNT_PATTERN = re.compile(
    r"\b(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
    r"\s*[- ]?(?:seat|seater|person|people)\b"
)
_TABLE_COUNT_PATTERN = re.compile(
    r"\b(?:dining[\s-]*table|table)\b.{0,25}?\b"
    r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b"
)


@dataclass(frozen=True, slots=True)
class _RoomSnapshot:
    id: str
    name: str
    type: str
    polygon: tuple[tuple[float, float], ...] | None


@dataclass(frozen=True, slots=True)
class _WindowSnapshot:
    id: str
    room_id: str | None
    width_mm: float | None
    height_mm: float | None
    sill_height_mm: float | None
    orientation_deg: float | None


@dataclass(frozen=True, slots=True)
class _FurnitureSnapshot:
    id: str
    room_id: str | None
    type: str
    seats: int | None
    footprint: tuple[tuple[float, float], ...] | None
    required_clearance_mm: float | None


@dataclass(frozen=True, slots=True)
class _PlanSnapshot:
    present: bool
    north_angle_deg: float | None
    units: str | None
    metadata: dict[str, Any]
    project_extra: dict[str, Any]
    rooms: tuple[_RoomSnapshot, ...]
    windows: tuple[_WindowSnapshot, ...]
    furniture: tuple[_FurnitureSnapshot, ...]
    constraints: tuple[ApartmentConstraint, ...]
    adjacency_requirements: tuple[AdjacencyRequirement, ...]


class UncertaintyDetectionAgent:
    """Detect missing, ambiguous, contradictory, and unverified information early."""

    def __init__(
        self,
        gateway: LLMGateway | None = None,
        *,
        enable_semantic_analysis: bool = True,
    ) -> None:
        self._gateway = gateway or LLMGateway()
        self._enable_semantic_analysis = enable_semantic_analysis

    async def detect(
        self,
        original_brief: str,
        structured_brief: StructuredBrief,
        apartment_constraints: ApartmentConstraints | None = None,
        plan_data: ApartmentPlan | Mapping[str, Any] | None = None,
        *,
        use_semantic_analysis: bool | None = None,
    ) -> UncertaintyReport:
        """Return clarification questions and uncertainty records for the review."""
        snapshot = _snapshot_plan(plan_data, apartment_constraints)
        drafts: list[UncertaintyDraft] = []
        drafts.extend(_detect_plan_gaps(snapshot))
        drafts.extend(_detect_constraint_conflicts(snapshot, original_brief, structured_brief))
        drafts.extend(_detect_missing_required_rooms(snapshot, structured_brief))
        drafts.extend(_detect_room_usage(snapshot, structured_brief, original_brief))
        drafts.extend(_detect_dining_conflict(snapshot, structured_brief, original_brief))
        drafts.extend(_detect_assumptions(structured_brief, snapshot))
        drafts.extend(_detect_brief_unknowns(structured_brief))
        drafts.extend(_detect_missing_constraints(snapshot))

        should_use_llm = (
            self._enable_semantic_analysis
            if use_semantic_analysis is None
            else use_semantic_analysis
        )
        if should_use_llm:
            semantic_drafts = await self._semantic_detection(
                original_brief=original_brief,
                structured_brief=structured_brief,
                snapshot=snapshot,
                existing=drafts,
            )
            drafts.extend(semantic_drafts)

        report = _build_report(drafts)
        logger.info(
            "uncertainty_detection_completed",
            prompt_version=UNCERTAINTY_PROMPT_VERSION,
            uncertainty_count=len(report.uncertainties),
            clarification_question_count=len(report.clarification_questions),
            semantic_analysis=should_use_llm,
        )
        return report

    async def _semantic_detection(
        self,
        *,
        original_brief: str,
        structured_brief: StructuredBrief,
        snapshot: _PlanSnapshot,
        existing: list[UncertaintyDraft],
    ) -> list[UncertaintyDraft]:
        """Run the optional LLM semantic pass and degrade to deterministic output on failure."""
        constraints_payload = {
            "constraints": [item.model_dump() for item in snapshot.constraints],
            "adjacency_requirements": [
                item.model_dump() for item in snapshot.adjacency_requirements
            ],
        }
        system_prompt, user_prompt = build_uncertainty_prompt(
            original_brief=original_brief,
            structured_brief=structured_brief.model_dump(),
            apartment_constraints=constraints_payload,
            plan_summary=_plan_summary(snapshot),
            existing_uncertainties=[item.model_dump() for item in existing],
        )
        try:
            result = await self._gateway.structured(
                output_schema=UncertaintyExtraction,
                messages=[
                    SystemMessage(content=system_prompt),
                    HumanMessage(content=user_prompt),
                ],
                operation="uncertainty_detection",
            )
        except (LLMConfigurationError, LLMError) as exc:
            logger.warning(
                "uncertainty_semantic_analysis_failed",
                error_code=exc.code,
                error_type=type(exc).__name__,
            )
            return []
        logger.info(
            "uncertainty_semantic_analysis_completed",
            model=result.usage.model,
            attempts=result.attempts,
            repaired=result.repaired,
            total_tokens=result.usage.total_tokens,
            uncertainty_count=len(result.output.uncertainties),
        )
        return list(result.output.uncertainties)


def _draft(
    description: str,
    uncertainty_type: UncertaintyType,
    impact: UncertaintyImpact,
    confidence: float,
    clarification_question: str,
    source_references: Iterable[str] = (),
) -> UncertaintyDraft:
    """Build one uncertainty draft with normalized source references."""
    return UncertaintyDraft(
        description=description,
        type=uncertainty_type,
        impact=impact,
        confidence=confidence,
        clarification_question=clarification_question,
        source_references=_unique_strings(source_references),
    )


def _snapshot_plan(
    plan_data: ApartmentPlan | Mapping[str, Any] | None,
    apartment_constraints: ApartmentConstraints | None,
) -> _PlanSnapshot:
    """Normalize strict plan models and partial raw plan dictionaries into one view."""
    if isinstance(plan_data, ApartmentPlan):
        constraints = (
            tuple(apartment_constraints.constraints)
            if apartment_constraints is not None
            else tuple(plan_data.constraints)
        )
        adjacency = (
            tuple(apartment_constraints.adjacency_requirements)
            if apartment_constraints is not None
            else tuple(plan_data.adjacency_requirements)
        )
        rooms = tuple(
            _RoomSnapshot(
                id=room.id,
                name=room.name,
                type=room.type,
                polygon=tuple((float(point[0]), float(point[1])) for point in room.polygon),
            )
            for level in plan_data.levels
            for room in level.rooms
        )
        windows = tuple(
            _WindowSnapshot(
                id=window.id,
                room_id=window.room_id,
                width_mm=float(window.width_mm),
                height_mm=(float(window.height_mm) if window.height_mm is not None else None),
                sill_height_mm=(
                    float(window.sill_height_mm) if window.sill_height_mm is not None else None
                ),
                orientation_deg=float(window.orientation_deg),
            )
            for level in plan_data.levels
            for window in level.windows
        )
        furniture = tuple(
            _FurnitureSnapshot(
                id=item.id,
                room_id=item.room_id,
                type=item.type,
                seats=_parse_seat_count(item.type),
                footprint=tuple((float(point[0]), float(point[1])) for point in item.footprint),
                required_clearance_mm=(
                    float(item.required_clearance_mm)
                    if item.required_clearance_mm is not None
                    else None
                ),
            )
            for level in plan_data.levels
            for item in level.furniture
        )
        return _PlanSnapshot(
            present=True,
            north_angle_deg=plan_data.project.north_angle_deg,
            units=plan_data.project.units,
            metadata=dict(plan_data.metadata),
            project_extra={
                "id": plan_data.project.id,
                "name": plan_data.project.name,
                "units": plan_data.project.units,
                "north_angle_deg": plan_data.project.north_angle_deg,
            },
            rooms=rooms,
            windows=windows,
            furniture=furniture,
            constraints=constraints,
            adjacency_requirements=adjacency,
        )

    if not isinstance(plan_data, Mapping) or not plan_data:
        constraints = (
            tuple(apartment_constraints.constraints) if apartment_constraints is not None else ()
        )
        adjacency = (
            tuple(apartment_constraints.adjacency_requirements)
            if apartment_constraints is not None
            else ()
        )
        return _PlanSnapshot(
            present=False,
            north_angle_deg=None,
            units=None,
            metadata={},
            project_extra={},
            rooms=(),
            windows=(),
            furniture=(),
            constraints=constraints,
            adjacency_requirements=adjacency,
        )

    project = _as_mapping(plan_data.get("project"))
    metadata = dict(_as_mapping(plan_data.get("metadata")))
    north_value = _coerce_float(project.get("north_angle_deg"))
    units_raw = project.get("units")
    units = str(units_raw) if isinstance(units_raw, str) and units_raw.strip() else None
    levels = _as_sequence(plan_data.get("levels"))
    if not levels and "rooms" in plan_data:
        levels = [plan_data]

    rooms_list: list[_RoomSnapshot] = []
    windows_list: list[_WindowSnapshot] = []
    furniture_list: list[_FurnitureSnapshot] = []
    room_index = 0
    window_index = 0
    furniture_index = 0
    for level in levels:
        level_mapping = _as_mapping(level)
        for room_raw in _as_sequence(level_mapping.get("rooms")):
            room = _as_mapping(room_raw)
            room_index += 1
            room_id = str(room.get("id") or f"room-{room_index}")
            room_type = str(room.get("type") or "unknown")
            room_name = str(room.get("name") or room_type)
            rooms_list.append(
                _RoomSnapshot(
                    id=room_id,
                    name=room_name,
                    type=room_type,
                    polygon=_coerce_polygon(room.get("polygon")),
                )
            )
        for window_raw in _as_sequence(level_mapping.get("windows")):
            window = _as_mapping(window_raw)
            window_index += 1
            room_id_raw = window.get("room_id")
            windows_list.append(
                _WindowSnapshot(
                    id=str(window.get("id") or f"window-{window_index}"),
                    room_id=str(room_id_raw) if room_id_raw is not None else None,
                    width_mm=_coerce_float(window.get("width_mm")),
                    height_mm=_coerce_float(window.get("height_mm")),
                    sill_height_mm=_coerce_float(window.get("sill_height_mm")),
                    orientation_deg=_coerce_float(window.get("orientation_deg")),
                )
            )
        for item_raw in _as_sequence(level_mapping.get("furniture")):
            item = _as_mapping(item_raw)
            furniture_index += 1
            item_id = str(item.get("id") or f"furniture-{furniture_index}")
            item_type = str(item.get("type") or item.get("name") or "unknown")
            seat_count = _coerce_int(item.get("seats"))
            if seat_count is None:
                seat_count = _coerce_int(item.get("seat_count"))
            if seat_count is None:
                seat_count = _coerce_int(item.get("capacity"))
            if seat_count is None:
                item_text = " ".join(
                    str(value)
                    for value in (
                        item.get("type"),
                        item.get("name"),
                        item.get("label"),
                        item.get("description"),
                    )
                    if value is not None
                )
                seat_count = _parse_seat_count(item_text)
            room_id_raw = item.get("room_id")
            furniture_list.append(
                _FurnitureSnapshot(
                    id=item_id,
                    room_id=str(room_id_raw) if room_id_raw is not None else None,
                    type=item_type,
                    seats=seat_count,
                    footprint=_coerce_polygon(item.get("footprint")),
                    required_clearance_mm=_coerce_float(item.get("required_clearance_mm")),
                )
            )

    if apartment_constraints is not None:
        constraints = tuple(apartment_constraints.constraints)
        adjacency = tuple(apartment_constraints.adjacency_requirements)
    else:
        constraints, adjacency = _parse_constraints(
            plan_data.get("constraints"),
            plan_data.get("adjacency_requirements"),
        )

    return _PlanSnapshot(
        present=True,
        north_angle_deg=north_value,
        units=units,
        metadata=metadata,
        project_extra=dict(project),
        rooms=tuple(rooms_list),
        windows=tuple(windows_list),
        furniture=tuple(furniture_list),
        constraints=constraints,
        adjacency_requirements=adjacency,
    )


def _parse_constraints(
    raw_constraints: object,
    raw_adjacency: object,
) -> tuple[tuple[ApartmentConstraint, ...], tuple[AdjacencyRequirement, ...]]:
    """Parse valid constraint models from partial raw plan data, skipping malformed items."""
    constraints: list[ApartmentConstraint] = []
    for item in _as_sequence(raw_constraints):
        if not isinstance(item, Mapping):
            continue
        try:
            constraints.append(ApartmentConstraint.model_validate(dict(item)))
        except ValidationError:
            continue
    adjacency: list[AdjacencyRequirement] = []
    for item in _as_sequence(raw_adjacency):
        if not isinstance(item, Mapping):
            continue
        try:
            adjacency.append(AdjacencyRequirement.model_validate(dict(item)))
        except ValidationError:
            continue
    return tuple(constraints), tuple(adjacency)


def _detect_plan_gaps(snapshot: _PlanSnapshot) -> list[UncertaintyDraft]:
    """Detect missing orientation, scale, rooms, and window sill-height data."""
    if not snapshot.present:
        return [
            _draft(
                "No apartment plan data was supplied; geometry, orientation, openings, "
                "and scale cannot be verified.",
                "missing_information",
                "high",
                0.99,
                "Can you provide the apartment plan data (rooms, walls, openings, scale, "
                "and north direction)?",
                ["plan_data"],
            )
        ]

    drafts: list[UncertaintyDraft] = []
    if snapshot.north_angle_deg is None:
        drafts.append(
            _draft(
                "North direction is missing from the plan; orientation-dependent daylight "
                "and privacy analysis cannot be confirmed.",
                "missing_information",
                "high",
                0.99,
                "What is the north direction (north angle in degrees) for the apartment plan?",
                ["project.north_angle_deg"],
            )
        )

    if snapshot.units is None:
        drafts.append(
            _draft(
                "Drawing scale and measurement units are missing from the plan; geometric "
                "dimensions may be unreliable.",
                "missing_information",
                "high",
                0.95,
                "What drawing scale and measurement units apply to the plan dimensions?",
                ["project.units"],
            )
        )
    else:
        scale_signals = _scale_unreliability_signals(snapshot)
        if scale_signals:
            drafts.append(
                _draft(
                    "Drawing scale may be unreliable based on the supplied plan metadata; "
                    "dimension-based conclusions should be treated as provisional.",
                    "ambiguous_requirement",
                    "high",
                    0.8,
                    "Can you confirm the drawing scale and verify that the plan dimensions "
                    "are reliable?",
                    scale_signals,
                )
            )

    if not snapshot.rooms:
        drafts.append(
            _draft(
                "Plan data contains no room geometry, so room counts and usage cannot be verified.",
                "missing_information",
                "high",
                0.9,
                "Can you provide the room list and room geometry for the apartment plan?",
                ["levels.rooms"],
            )
        )

    missing_sill_windows = [
        window.id for window in snapshot.windows if window.sill_height_mm is None
    ]
    missing_height_windows = [window.id for window in snapshot.windows if window.height_mm is None]
    missing_width_windows = [window.id for window in snapshot.windows if window.width_mm is None]
    dimension_gaps: list[str] = []
    missing_fields: list[str] = []
    if missing_sill_windows:
        dimension_gaps.append(
            f"Window sill heights are unavailable for: {', '.join(missing_sill_windows)}."
        )
        missing_fields.append("sill height")
    if missing_height_windows:
        dimension_gaps.append(
            f"Window heights are unavailable for: {', '.join(missing_height_windows)}."
        )
        missing_fields.append("height")
    if missing_width_windows:
        dimension_gaps.append(
            f"Window widths are unavailable for: {', '.join(missing_width_windows)}."
        )
        missing_fields.append("width")
    if dimension_gaps:
        affected_windows = _unique_strings(
            [*missing_sill_windows, *missing_height_windows, *missing_width_windows]
        )
        window_list = ", ".join(affected_windows)
        fields = ", ".join(missing_fields)
        drafts.append(
            _draft(
                " ".join(dimension_gaps),
                "missing_information",
                "medium",
                0.95,
                f"What are the missing window dimensions ({fields}) for windows {window_list}?",
                affected_windows,
            )
        )
    return drafts


def _scale_unreliability_signals(snapshot: _PlanSnapshot) -> list[str]:
    """Find metadata or project fields indicating an unreliable drawing scale."""
    signals: list[str] = []
    for root_name, mapping in (
        ("project", snapshot.project_extra),
        ("metadata", snapshot.metadata),
    ):
        for path, value in _walk_values(mapping, root_name):
            key = path.rsplit(".", 1)[-1].lower()
            key = key.split("[", maxsplit=1)[0]
            text_value = value.lower() if isinstance(value, str) else ""
            if "scale" not in key and "scale" not in text_value:
                continue
            unreliable_key = any(
                term in key
                for term in ("unreliable", "approximate", "approx", "unknown", "unverified")
            )
            reliable_key = any(
                term in key for term in ("reliable", "verified", "confirmed", "calibrated")
            )
            if isinstance(value, bool):
                if (reliable_key and not value) or (unreliable_key and value):
                    signals.append(path)
            elif value is None:
                signals.append(path)
            elif isinstance(value, str):
                if any(term in text_value for term in _UNRELIABLE_SCALE_TERMS):
                    signals.append(path)
            elif (
                isinstance(value, int | float) and not isinstance(value, bool) and float(value) == 0
            ):
                signals.append(path)
    return _unique_strings(signals)


def _detect_constraint_conflicts(
    snapshot: _PlanSnapshot,
    original_brief: str,
    structured_brief: StructuredBrief,
) -> list[UncertaintyDraft]:
    """Detect contradictory adjacency, numeric constraint, and brief-constraint pairs."""
    drafts: list[UncertaintyDraft] = []

    by_pair: dict[frozenset[str], list[AdjacencyRequirement]] = {}
    for requirement in snapshot.adjacency_requirements:
        pair = frozenset((requirement.room_a, requirement.room_b))
        by_pair.setdefault(pair, []).append(requirement)
    for pair, requirements in by_pair.items():
        relations = {item.relation for item in requirements}
        if {"required", "prohibited_direct_access"} <= relations:
            names = _room_display_names(snapshot, pair)
            ids = [item.id for item in requirements]
            drafts.append(
                _draft(
                    f"Adjacency requirements conflict for {names}: direct access is both "
                    "required and prohibited.",
                    "contradictory_requirement",
                    "high",
                    0.95,
                    f"Should {names} have direct access or be separated?",
                    ids,
                )
            )

    min_constraints: dict[tuple[str, str, str], list[ApartmentConstraint]] = {}
    max_constraints: dict[tuple[str, str, str], list[ApartmentConstraint]] = {}
    grouped_constraints: dict[tuple[str, str, str], list[ApartmentConstraint]] = {}
    for constraint in snapshot.constraints:
        related = _normalize_constraint_type(constraint.type)
        group_key = (constraint.type.strip().lower(), constraint.target, constraint.unit.lower())
        grouped_constraints.setdefault(group_key, []).append(constraint)
        if related is None:
            continue
        kind, base_type = related
        key = (base_type, constraint.target, constraint.unit.lower())
        if kind == "min":
            min_constraints.setdefault(key, []).append(constraint)
        else:
            max_constraints.setdefault(key, []).append(constraint)

    for key, minimums in min_constraints.items():
        maximums = max_constraints.get(key)
        if not maximums:
            continue
        for minimum in minimums:
            for maximum in maximums:
                if float(minimum.value) > float(maximum.value):
                    base_type, target, unit = key
                    drafts.append(
                        _draft(
                            f"Constraints {minimum.id} and {maximum.id} contradict each other: "
                            f"{base_type} on {target} must be at least {minimum.value:g} {unit} "
                            f"and at most {maximum.value:g} {unit}.",
                            "contradictory_requirement",
                            "high",
                            0.95,
                            f"Which value should apply for {base_type} on {target}: a minimum "
                            f"of {minimum.value:g} {unit} or a maximum of "
                            f"{maximum.value:g} {unit}?",
                            [minimum.id, maximum.id],
                        )
                    )

    for (constraint_type, target, unit), items in grouped_constraints.items():
        values = {round(float(item.value), 6) for item in items}
        if len(values) <= 1:
            continue
        ids = [item.id for item in items]
        value_summary = ", ".join(f"{item.id}={item.value:g} {unit}" for item in items)
        drafts.append(
            _draft(
                f"Multiple values are specified for {constraint_type} on {target}: "
                f"{value_summary}.",
                "ambiguous_requirement",
                "medium",
                0.85,
                f"Which value should be used for {constraint_type} on {target}?",
                ids,
            )
        )

    drafts.extend(_detect_brief_adjacency_conflicts(snapshot, original_brief, structured_brief))
    return drafts


def _detect_brief_adjacency_conflicts(
    snapshot: _PlanSnapshot,
    original_brief: str,
    structured_brief: StructuredBrief,
) -> list[UncertaintyDraft]:
    """Compare explicit brief preferences for kitchen/living openness with adjacency rules."""
    drafts: list[UncertaintyDraft] = []
    open_kitchen = _brief_requests_open_kitchen_living(original_brief, structured_brief)
    private_kitchen = _brief_requests_private_kitchen(original_brief, structured_brief)
    for requirement in snapshot.adjacency_requirements:
        first_name = _room_name(snapshot, requirement.room_a)
        second_name = _room_name(snapshot, requirement.room_b)
        names_lower = {first_name.lower(), second_name.lower()}
        involves_kitchen_living = any("kitchen" in name for name in names_lower) and any(
            "living" in name or "lounge" in name for name in names_lower
        )
        if not involves_kitchen_living:
            continue
        if requirement.relation == "prohibited_direct_access" and open_kitchen:
            drafts.append(
                _draft(
                    "The brief requests an open kitchen/living relationship while adjacency "
                    f"requirement {requirement.id} prohibits direct access between "
                    f"{first_name} and {second_name}.",
                    "contradictory_requirement",
                    "high",
                    0.8,
                    "Should the kitchen open directly to the living room or be separated from it?",
                    [requirement.id, "original_brief"],
                )
            )
        if requirement.relation == "required" and private_kitchen:
            drafts.append(
                _draft(
                    "The brief requests kitchen privacy while adjacency requirement "
                    f"{requirement.id} requires direct access between {first_name} and "
                    f"{second_name}.",
                    "contradictory_requirement",
                    "medium",
                    0.75,
                    "Should the kitchen be open and directly connected to the living room, "
                    "or kept private and enclosed?",
                    [requirement.id, "original_brief"],
                )
            )
    return drafts


def _detect_missing_required_rooms(
    snapshot: _PlanSnapshot,
    structured_brief: StructuredBrief,
) -> list[UncertaintyDraft]:
    """Detect required brief rooms that do not have a clear match in the plan."""
    if not snapshot.present or not snapshot.rooms:
        return []
    drafts: list[UncertaintyDraft] = []
    for required in structured_brief.required_rooms:
        matches = sum(
            1 for room in snapshot.rooms if _room_matches_requirement(required.name, room)
        )
        if matches >= required.quantity:
            continue
        drafts.append(
            _draft(
                f"Required room '{required.name}' (quantity {required.quantity}) has only "
                f"{matches} matching room(s) in the plan; the plan may be incomplete or room "
                "naming may differ.",
                "missing_information",
                "high",
                0.8,
                f"Where is '{required.name}' located on the plan, or should the plan be "
                "updated to include it?",
                [f"required_rooms:{required.name}"],
            )
        )
    return drafts


def _detect_room_usage(
    snapshot: _PlanSnapshot,
    structured_brief: StructuredBrief,
    original_brief: str,
) -> list[UncertaintyDraft]:
    """Detect dual-purpose room labels and likely bedroom/study/guest ambiguity."""
    if not snapshot.present or not snapshot.rooms:
        return []
    combined_text = _brief_combined_text(original_brief, structured_brief)
    work_from_home = any(term in combined_text for term in _WORK_FROM_HOME_TERMS)
    hosts_guests = any(term in combined_text for term in _GUEST_TERMS)
    bedroom_rooms = [
        room
        for room in snapshot.rooms
        if "bedroom" in room.name.lower() or "bedroom" in room.type.lower()
    ]
    drafts: list[UncertaintyDraft] = []
    flagged_rooms: set[str] = set()
    for room in snapshot.rooms:
        name_lower = room.name.lower()
        type_lower = room.type.lower()
        has_dual_label = "/" in room.name or " or " in name_lower
        mixed_bedroom_study = "bedroom" in name_lower and any(
            term in name_lower for term in ("study", "office")
        )
        mixed_study_guest = any(term in name_lower for term in ("study", "office")) and any(
            term in name_lower for term in ("guest", "bedroom")
        )
        name_type_mismatch = ("study" in name_lower and "bedroom" in type_lower) or (
            "bedroom" in name_lower and "study" in type_lower
        )
        if has_dual_label or mixed_bedroom_study or mixed_study_guest or name_type_mismatch:
            flagged_rooms.add(room.id)
            drafts.append(
                _draft(
                    f"Room '{room.name}' carries multiple potential uses, making its intended "
                    "purpose ambiguous.",
                    "ambiguous_requirement",
                    "medium",
                    0.9,
                    f"Which primary use should '{room.name}' have (for example bedroom, "
                    "study, or guest room)?",
                    [room.id],
                )
            )
            continue
        is_secondary_bedroom = (
            len(bedroom_rooms) >= 2
            and any(word in name_lower or word in type_lower for word in ("bedroom", "bed"))
            and not any(word in name_lower for word in ("primary", "master", "main"))
        )
        if (
            is_secondary_bedroom
            and work_from_home
            and hosts_guests
            and room.id not in flagged_rooms
        ):
            flagged_rooms.add(room.id)
            drafts.append(
                _draft(
                    f"Room '{room.name}' may be used as a bedroom, work-from-home study, or "
                    "occasional guest room; its intended use is ambiguous given the brief.",
                    "ambiguous_requirement",
                    "medium",
                    0.72,
                    f"How should '{room.name}' be used: a bedroom, a work-from-home study, "
                    "or occasional guest accommodation?",
                    [room.id, "structured_brief.functional_requirements"],
                )
            )
    return drafts


def _detect_dining_conflict(
    snapshot: _PlanSnapshot,
    structured_brief: StructuredBrief,
    original_brief: str,
) -> list[UncertaintyDraft]:
    """Detect a potentially oversized dining table against an open living preference."""
    if not _brief_requests_open_living(original_brief, structured_brief):
        return []
    seat_counts: list[int] = []
    source_references: list[str] = []
    for requirement in structured_brief.furniture_requirements:
        text = " ".join([requirement.item, *requirement.requirements])
        seats = _large_dining_seats(text)
        if seats is not None:
            seat_counts.append(seats)
            source_references.append(f"furniture_requirement:{requirement.item}")
    brief_seats = _large_dining_seats(original_brief)
    if brief_seats is not None:
        seat_counts.append(brief_seats)
        source_references.append("original_brief")
    for item in snapshot.furniture:
        text = item.type
        seats = item.seats if item.seats is not None and item.seats >= 6 else None
        if seats is None and ("dining" in text.lower() or "table" in text.lower()):
            seats = _large_dining_seats(text)
        if seats is not None:
            seat_counts.append(seats)
            source_references.append(item.id)
    if not seat_counts:
        return []
    seats = max(seat_counts)
    return [
        _draft(
            f"A {seats}-seat dining table requirement may conflict with the open living space "
            "preference; a large table can dominate or obstruct the open living area.",
            "contradictory_requirement",
            "high",
            0.7,
            f"Is a {seats}-seat dining table mandatory, or would a smaller or convertible "
            "table be acceptable to preserve the open living space?",
            source_references,
        )
    ]


def _detect_assumptions(
    structured_brief: StructuredBrief,
    snapshot: _PlanSnapshot,
) -> list[UncertaintyDraft]:
    """Surface assumptions that have not been verified against the original brief."""
    assumptions = list(structured_brief.assumptions)
    metadata_assumptions = snapshot.metadata.get("assumptions")
    if isinstance(metadata_assumptions, list):
        assumptions.extend(str(item) for item in metadata_assumptions if isinstance(item, str))
    drafts: list[UncertaintyDraft] = []
    for assumption in _unique_strings(assumptions):
        drafts.append(
            _draft(
                f"Unverified assumption: {assumption}.",
                "unsupported_assumption",
                "medium",
                0.7,
                f"Can you confirm or correct this assumption: {assumption}?",
                ["structured_brief.assumptions"],
            )
        )
    return drafts


def _detect_brief_unknowns(structured_brief: StructuredBrief) -> list[UncertaintyDraft]:
    """Convert unknown markers from the structured brief into clarification items."""
    drafts: list[UncertaintyDraft] = []
    for unknown_item in _unique_strings(structured_brief.unknowns):
        target = _unknown_target(unknown_item)
        if not target:
            continue
        drafts.append(
            _draft(
                f"Missing information: {target} is not specified in the brief.",
                "missing_information",
                "medium",
                0.9,
                _question_for_unknown(target),
                ["structured_brief.unknowns"],
            )
        )
    return drafts


def _detect_missing_constraints(snapshot: _PlanSnapshot) -> list[UncertaintyDraft]:
    """Flag a complete absence of measurable and adjacency constraints."""
    if not snapshot.present and not snapshot.constraints and not snapshot.adjacency_requirements:
        return []
    if snapshot.constraints or snapshot.adjacency_requirements:
        return []
    return [
        _draft(
            "No apartment constraints or adjacency requirements were supplied; constraint "
            "compliance cannot be verified.",
            "missing_information",
            "medium",
            0.8,
            "Are there any mandatory apartment constraints such as dimensions, adjacency, "
            "clearances, or accessibility requirements?",
            ["apartment_constraints"],
        )
    ]


def _build_report(drafts: Iterable[UncertaintyDraft]) -> UncertaintyReport:
    """Deduplicate, prioritize, and assign stable IDs to uncertainty records."""
    unique: list[UncertaintyDraft] = []
    for candidate in drafts:
        if any(_is_duplicate(candidate, existing) for existing in unique):
            continue
        unique.append(candidate)
    unique.sort(key=lambda item: (_IMPACT_ORDER[item.impact], -item.confidence))
    uncertainties = [
        Uncertainty(id=f"UNC-{index:03d}", **item.model_dump())
        for index, item in enumerate(unique, start=1)
    ]
    questions = _unique_strings(item.clarification_question for item in uncertainties)
    return UncertaintyReport(
        clarification_questions=questions,
        uncertainties=uncertainties,
    )


def _is_duplicate(first: UncertaintyDraft, second: UncertaintyDraft) -> bool:
    """Treat near-identical descriptions or identical questions of the same type as duplicates."""
    if _normalize_text(first.clarification_question) == _normalize_text(
        second.clarification_question
    ):
        return True
    if first.type != second.type:
        return False
    first_tokens = set(_normalize_text(first.description).split())
    second_tokens = set(_normalize_text(second.description).split())
    if not first_tokens or not second_tokens:
        return False
    union = first_tokens | second_tokens
    return len(first_tokens & second_tokens) / len(union) >= 0.75


def _plan_summary(snapshot: _PlanSnapshot) -> dict[str, Any]:
    """Build a compact, JSON-serializable plan summary for the semantic LLM pass."""
    project: dict[str, Any] = {
        "north_angle_deg": snapshot.north_angle_deg,
        "units": snapshot.units,
    }
    for key, value in snapshot.project_extra.items():
        if key not in project:
            project[key] = value
    return {
        "plan_available": snapshot.present,
        "project": project,
        "metadata": snapshot.metadata,
        "rooms": [
            {
                "id": room.id,
                "name": room.name,
                "type": room.type,
                "polygon": room.polygon,
            }
            for room in snapshot.rooms
        ],
        "windows": [
            {
                "id": window.id,
                "room_id": window.room_id,
                "width_mm": window.width_mm,
                "height_mm": window.height_mm,
                "sill_height_mm": window.sill_height_mm,
                "orientation_deg": window.orientation_deg,
            }
            for window in snapshot.windows
        ],
        "furniture": [
            {
                "id": item.id,
                "room_id": item.room_id,
                "type": item.type,
                "seats": item.seats,
                "footprint": item.footprint,
                "required_clearance_mm": item.required_clearance_mm,
            }
            for item in snapshot.furniture
        ],
        "constraints": [item.model_dump() for item in snapshot.constraints],
        "adjacency_requirements": [item.model_dump() for item in snapshot.adjacency_requirements],
    }


def _as_mapping(value: object) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    return {}


def _as_sequence(value: object) -> list[Any]:
    if isinstance(value, list):
        return value
    return []


def _coerce_float(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _coerce_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _coerce_polygon(value: object) -> tuple[tuple[float, float], ...] | None:
    points: list[tuple[float, float]] = []
    for point in _as_sequence(value):
        if not isinstance(point, list | tuple) or len(point) < 2:
            continue
        x = _coerce_float(point[0])
        y = _coerce_float(point[1])
        if x is not None and y is not None:
            points.append((x, y))
    return tuple(points) if points else None


def _parse_seat_count(text: str) -> int | None:
    lower = text.lower()
    if "dining" not in lower and "table" not in lower:
        return None
    matches = list(_SEAT_COUNT_PATTERN.finditer(lower))
    counts = [_seat_token_to_int(match.group(1)) for match in matches]
    valid = [count for count in counts if count is not None]
    if valid:
        return max(valid)
    table_matches = list(_TABLE_COUNT_PATTERN.finditer(lower))
    table_counts = [_seat_token_to_int(match.group(1)) for match in table_matches]
    table_valid = [count for count in table_counts if count is not None]
    return max(table_valid) if table_valid else None


def _large_dining_seats(text: str) -> int | None:
    seats = _parse_seat_count(text)
    if seats is not None and seats >= 6:
        return seats
    return None


def _seat_token_to_int(token: str) -> int | None:
    lower = token.lower()
    if lower in _SEAT_WORDS:
        return _SEAT_WORDS[lower]
    try:
        return int(lower)
    except ValueError:
        return None


def _walk_values(value: object, path: str) -> Iterable[tuple[str, object]]:
    if isinstance(value, Mapping):
        for key, child in value.items():
            key_str = str(key)
            child_path = f"{path}.{key_str}" if path else key_str
            yield child_path, child
            yield from _walk_values(child, child_path)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _walk_values(child, f"{path}[{index}]")


def _normalize_constraint_type(
    constraint_type: str,
) -> tuple[str, str] | None:
    normalized = constraint_type.strip().lower().replace("-", "_").replace(" ", "_")
    for kind in ("min", "max"):
        prefix = f"{kind}_"
        if normalized.startswith(prefix) and len(normalized) > len(prefix):
            return kind, normalized[len(prefix) :]
    return None


def _room_name(snapshot: _PlanSnapshot, room_id: str) -> str:
    for room in snapshot.rooms:
        if room.id == room_id:
            return room.name
    return room_id


def _room_display_names(snapshot: _PlanSnapshot, room_ids: frozenset[str]) -> str:
    names = sorted(_room_name(snapshot, room_id) for room_id in room_ids)
    return " and ".join(names) if names else "the referenced rooms"


def _room_tokens(name: str) -> set[str]:
    tokens = {
        _ROOM_ALIASES.get(token, token)
        for token in re.findall(r"[a-z0-9]+", name.lower())
        if token not in _ROOM_STOPWORDS
    }
    return tokens


def _room_matches_requirement(required_name: str, room: _RoomSnapshot) -> bool:
    required_tokens = _room_tokens(required_name)
    if not required_tokens:
        return False
    room_tokens = _room_tokens(room.name) | _room_tokens(room.type)
    return required_tokens <= room_tokens or room_tokens <= required_tokens


def _brief_combined_text(original_brief: str, structured_brief: StructuredBrief) -> str:
    parts = [
        original_brief,
        *structured_brief.client_preferences,
        *structured_brief.functional_requirements,
        *structured_brief.apartment_constraints,
        *structured_brief.success_criteria,
        *(room.name for room in structured_brief.required_rooms),
    ]
    return " ".join(parts).lower()


def _brief_requests_open_living(
    original_brief: str,
    structured_brief: StructuredBrief,
) -> bool:
    text = _brief_combined_text(original_brief, structured_brief)
    return bool(_OPEN_LIVING_PATTERN.search(text))


def _brief_requests_open_kitchen_living(
    original_brief: str,
    structured_brief: StructuredBrief,
) -> bool:
    text = _brief_combined_text(original_brief, structured_brief)
    return bool(_OPEN_KITCHEN_LIVING_PATTERN.search(text))


def _brief_requests_private_kitchen(
    original_brief: str,
    structured_brief: StructuredBrief,
) -> bool:
    text = _brief_combined_text(original_brief, structured_brief)
    return any(term in text for term in _PRIVATE_KITCHEN_TERMS)


def _unknown_target(unknown_item: str) -> str:
    cleaned = unknown_item.strip().rstrip(".")
    lower = cleaned.lower()
    if lower.endswith(f": {UNKNOWN}"):
        cleaned = cleaned[: -len(f": {UNKNOWN}")].strip()
        lower = cleaned.lower()
    elif lower.endswith(f" {UNKNOWN}"):
        cleaned = cleaned[: -len(f" {UNKNOWN}")].strip()
        lower = cleaned.lower()
    if not cleaned:
        return ""
    return cleaned.replace("_", " ")


def _question_for_unknown(target: str) -> str:
    lower = target.lower()
    known_questions: tuple[tuple[str, str], ...] = (
        ("required rooms", "Which rooms are required in the apartment?"),
        ("required room", "Which rooms are required in the apartment?"),
        ("client preferences", "What are the client's design preferences?"),
        (
            "functional requirements",
            "What functional requirements must the apartment satisfy?",
        ),
        (
            "apartment constraints",
            "What apartment constraints must be respected?",
        ),
        (
            "furniture requirements",
            "What furniture requirements does the client have?",
        ),
        (
            "success criteria",
            "What are the success criteria for the design review?",
        ),
    )
    for key, question in known_questions:
        if key == lower:
            return question
    if lower.startswith("room purpose for "):
        room_name = target[len("room purpose for ") :].strip()
        return f"What is the intended purpose of {room_name}?"
    return f"Please clarify the following missing information: {target}?"


def _normalize_text(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.lower()))


def _unique_strings(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for value in values:
        stripped = value.strip()
        if not stripped or stripped in seen:
            continue
        seen.add(stripped)
        cleaned.append(stripped)
    return cleaned

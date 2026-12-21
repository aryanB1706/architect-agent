"""Pydantic v2 models for structured JSON apartment plans."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field, FiniteFloat, field_validator, model_validator

from app.schemas.base import Schema

Coordinate = tuple[FiniteFloat, FiniteFloat]
Polygon = Annotated[list[Coordinate], Field(min_length=3)]


class ClientBrief(Schema):
    """The client's plain-language request and explicit goals."""

    text: str = Field(min_length=1, max_length=20_000)
    goals: list[str] = Field(default_factory=list, max_length=100)
    assumptions: list[str] = Field(default_factory=list, max_length=100)


class ProjectInfo(Schema):
    """Project metadata required to interpret plan geometry."""

    id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=256)
    units: Literal["mm"] = "mm"
    north_angle_deg: FiniteFloat | None = Field(default=None, ge=0, lt=360)


class ApartmentConstraint(Schema):
    """A measurable design constraint supplied with the apartment plan."""

    id: str = Field(min_length=1, max_length=128)
    type: str = Field(min_length=1, max_length=128)
    target: str = Field(min_length=1, max_length=128)
    value: FiniteFloat
    unit: str = Field(min_length=1, max_length=32)
    priority: Literal["critical", "high", "medium", "low"] = "medium"
    source: str = Field(default="brief", min_length=1, max_length=64)


class AdjacencyRequirement(Schema):
    """A required or prohibited relationship between two rooms."""

    id: str = Field(min_length=1, max_length=128)
    room_a: str = Field(min_length=1, max_length=128)
    room_b: str = Field(min_length=1, max_length=128)
    relation: Literal["required", "prohibited_direct_access"]
    priority: Literal["critical", "high", "medium", "low"] = "medium"
    source: str = Field(default="brief", min_length=1, max_length=64)

    @model_validator(mode="after")
    def rooms_must_differ(self) -> AdjacencyRequirement:
        if self.room_a == self.room_b:
            raise ValueError("room_a and room_b must identify different rooms")
        return self


class ApartmentConstraints(Schema):
    """The full set of measurable and room-adjacency requirements."""

    constraints: list[ApartmentConstraint] = Field(default_factory=list, max_length=1000)
    adjacency_requirements: list[AdjacencyRequirement] = Field(
        default_factory=list,
        max_length=1000,
    )


class RoomGeometry(Schema):
    """A room represented by its identifier and planar polygon."""

    id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    type: str = Field(min_length=1, max_length=64)
    polygon: Polygon

    @field_validator("polygon")
    @classmethod
    def validate_polygon(cls, points: list[Coordinate]) -> list[Coordinate]:
        return validate_polygon(points)


class WallGeometry(Schema):
    """A wall segment referenced by doors and windows."""

    id: str = Field(min_length=1, max_length=128)
    start: Coordinate
    end: Coordinate
    thickness_mm: FiniteFloat = Field(gt=0)
    type: Literal["exterior", "interior"]

    @model_validator(mode="after")
    def endpoints_must_differ(self) -> WallGeometry:
        if self.start == self.end:
            raise ValueError("wall start and end must differ")
        return self


class WindowGeometry(Schema):
    """A window opening attached to a room and wall."""

    id: str = Field(min_length=1, max_length=128)
    room_id: str = Field(min_length=1, max_length=128)
    wall_id: str = Field(min_length=1, max_length=128)
    position: Coordinate
    width_mm: FiniteFloat = Field(gt=0)
    orientation_deg: FiniteFloat = Field(ge=0, lt=360)
    height_mm: FiniteFloat | None = Field(default=None, gt=0)
    sill_height_mm: FiniteFloat | None = Field(default=None, ge=0)


class DoorGeometry(Schema):
    """A door opening, its wall, and the two spaces it connects."""

    id: str = Field(min_length=1, max_length=128)
    type: str = Field(min_length=1, max_length=64)
    wall_id: str = Field(min_length=1, max_length=128)
    position: Coordinate
    width_mm: FiniteFloat = Field(gt=0)
    connects: tuple[str, str]

    @model_validator(mode="after")
    def connected_spaces_must_differ(self) -> DoorGeometry:
        if self.connects[0] == self.connects[1]:
            raise ValueError("a door must connect two different spaces")
        return self


class FurnitureObject(Schema):
    """Furniture placement and its required clearance."""

    id: str = Field(min_length=1, max_length=128)
    room_id: str = Field(min_length=1, max_length=128)
    type: str = Field(min_length=1, max_length=64)
    footprint: Polygon
    required_clearance_mm: FiniteFloat | None = Field(default=None, ge=0)

    @field_validator("footprint")
    @classmethod
    def validate_footprint(cls, points: list[Coordinate]) -> list[Coordinate]:
        return validate_polygon(points)


class ApartmentLevel(Schema):
    """Geometry and objects for one apartment level."""

    id: str = Field(min_length=1, max_length=128)
    elevation_mm: FiniteFloat = 0
    rooms: list[RoomGeometry] = Field(min_length=1, max_length=500)
    walls: list[WallGeometry] = Field(default_factory=list, max_length=5000)
    doors: list[DoorGeometry] = Field(default_factory=list, max_length=2000)
    windows: list[WindowGeometry] = Field(default_factory=list, max_length=2000)
    furniture: list[FurnitureObject] = Field(default_factory=list, max_length=5000)


class ApartmentPlan(Schema):
    """Validated JSON input for one apartment review."""

    schema_version: Literal["1.0"]
    project: ProjectInfo
    brief: ClientBrief
    levels: list[ApartmentLevel] = Field(min_length=1, max_length=50)
    constraints: list[ApartmentConstraint] = Field(default_factory=list, max_length=1000)
    adjacency_requirements: list[AdjacencyRequirement] = Field(
        default_factory=list,
        max_length=1000,
    )
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_references_and_ids(self) -> ApartmentPlan:
        entity_ids: list[str] = []
        room_ids: set[str] = set()
        wall_ids: set[str] = set()
        doors: list[DoorGeometry] = []
        windows: list[WindowGeometry] = []
        furniture: list[FurnitureObject] = []

        for level in self.levels:
            entity_ids.append(level.id)
            for room in level.rooms:
                entity_ids.append(room.id)
                room_ids.add(room.id)
            for wall in level.walls:
                entity_ids.append(wall.id)
                wall_ids.add(wall.id)
            for door in level.doors:
                entity_ids.append(door.id)
                doors.append(door)
            for window in level.windows:
                entity_ids.append(window.id)
                windows.append(window)
            for item in level.furniture:
                entity_ids.append(item.id)
                furniture.append(item)

        entity_ids.extend(item.id for item in self.constraints)
        entity_ids.extend(item.id for item in self.adjacency_requirements)
        if len(entity_ids) != len(set(entity_ids)):
            raise ValueError("plan entity identifiers must be unique")

        for door in doors:
            if door.wall_id not in wall_ids:
                raise ValueError(f"door {door.id!r} references an unknown wall")
            for connected_space in door.connects:
                if connected_space != "exterior" and connected_space not in room_ids:
                    raise ValueError(f"door {door.id!r} references an unknown room")
        for window in windows:
            if window.room_id not in room_ids or window.wall_id not in wall_ids:
                raise ValueError(f"window {window.id!r} references an unknown room or wall")
        for item in furniture:
            if item.room_id not in room_ids:
                raise ValueError(f"furniture {item.id!r} references an unknown room")
        for requirement in self.adjacency_requirements:
            if requirement.room_a not in room_ids or requirement.room_b not in room_ids:
                raise ValueError(
                    f"adjacency requirement {requirement.id!r} references an unknown room"
                )
        return self

    @property
    def apartment_constraints(self) -> ApartmentConstraints:
        """Return the plan's two constraint collections as one schema object."""
        return ApartmentConstraints(
            constraints=self.constraints,
            adjacency_requirements=self.adjacency_requirements,
        )


def validate_polygon(points: list[Coordinate]) -> list[Coordinate]:
    """Reject closed or zero-area polygon rings."""
    if points[0] == points[-1]:
        raise ValueError("polygon rings must not repeat the first point at the end")
    doubled_area = sum(
        float(points[index][0]) * float(points[(index + 1) % len(points)][1])
        - float(points[(index + 1) % len(points)][0]) * float(points[index][1])
        for index in range(len(points))
    )
    if doubled_area == 0:
        raise ValueError("polygon must have non-zero area")
    return points

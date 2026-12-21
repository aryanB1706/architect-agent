"""Schemas returned by deterministic architectural geometry tools."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, FiniteFloat

from app.schemas.base import Schema
from app.schemas.evidence import Evidence

MeasurementBasis = Literal["measured", "assumption"]


class Measurement(Schema):
    """A numeric measurement with an explicit unit and basis."""

    value: FiniteFloat
    unit: str = Field(min_length=1, max_length=32)
    basis: MeasurementBasis = "measured"


class PointMeasurement(Schema):
    """A two-dimensional point measured in plan coordinates."""

    x: Measurement
    y: Measurement


class BoundingBoxMeasurement(Schema):
    """Axis-aligned bounding box extents measured in plan coordinates."""

    min_x: Measurement
    max_x: Measurement
    min_y: Measurement
    max_y: Measurement


class CalculationDetails(Schema):
    """How a deterministic geometry result was computed."""

    tool: str = Field(min_length=1, max_length=128)
    method: str = Field(min_length=1, max_length=1000)
    formula: str | None = Field(default=None, max_length=1000)
    inputs: dict[str, Any] = Field(default_factory=dict)
    assumptions: list[str] = Field(default_factory=list, max_length=50)
    unsupported: bool = False
    limitations: list[str] = Field(default_factory=list, max_length=50)
    notes: list[str] = Field(default_factory=list, max_length=100)


class GeometryIssue(Schema):
    """A validation error or warning for a plan geometry payload."""

    code: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=1000)
    severity: Literal["error", "warning"] = "error"
    subject_ids: list[str] = Field(default_factory=list, max_length=100)


class BaseGeometryResult(Schema):
    """Common envelope for deterministic geometry tool results."""

    tool: str = Field(min_length=1, max_length=128)
    supported: bool = True
    warnings: list[str] = Field(default_factory=list, max_length=100)
    calculation: CalculationDetails
    evidence: list[Evidence] = Field(default_factory=list, max_length=200)


class RoomDimensionsResult(BaseGeometryResult):
    """Axis-aligned envelope dimensions for one room."""

    room_id: str
    room_name: str | None = None
    room_type: str | None = None
    width: Measurement | None = None
    depth: Measurement | None = None
    bounding_box: BoundingBoxMeasurement | None = None


class RoomAreaResult(BaseGeometryResult):
    """Planar floor area for one room polygon."""

    room_id: str
    room_name: str | None = None
    area: Measurement | None = None


class AdjacentRoomInfo(Schema):
    """One room sharing a boundary segment with the queried room."""

    room_id: str
    room_name: str
    room_type: str
    shared_boundary_length: Measurement


class AdjacentRoomsResult(BaseGeometryResult):
    """Rooms sharing a measured boundary segment with the queried room."""

    room_id: str
    adjacent_rooms: list[AdjacentRoomInfo] = Field(default_factory=list)


class RoomConnectionInfo(Schema):
    """One door connection incident to the queried room."""

    door_id: str
    door_type: str
    wall_id: str
    connects: list[str]
    other_space_id: str
    other_room_name: str | None = None
    width: Measurement


class RoomConnectionsResult(BaseGeometryResult):
    """Door-based connections for one room."""

    room_id: str
    connections: list[RoomConnectionInfo] = Field(default_factory=list)


class WindowInfo(Schema):
    """Measured and missing attributes for one window present in the plan."""

    window_id: str
    room_id: str
    room_name: str | None = None
    wall_id: str
    width: Measurement
    height: Measurement | None = None
    sill_height: Measurement | None = None
    orientation: Measurement
    position: PointMeasurement
    missing_dimensions: list[str] = Field(default_factory=list, max_length=10)


class WindowInformationResult(BaseGeometryResult):
    """Window information for all windows or one room without inventing locations."""

    room_id: str | None = None
    north_angle: Measurement | None = None
    windows: list[WindowInfo] = Field(default_factory=list)


class FurnitureClearanceResult(BaseGeometryResult):
    """Measured clearance between a furniture footprint and its room boundary."""

    furniture_id: str
    furniture_type: str | None = None
    room_id: str | None = None
    available_clearance: Measurement | None = None
    required_clearance: Measurement | None = None
    within_room: bool | None = None
    compliance_status: Literal["pass", "fail", "unknown"] = "unknown"


class PlanGeometryValidationResult(BaseGeometryResult):
    """Schema and geometric validity report for a structured plan payload."""

    valid: bool
    plan_hash: str
    issue_count: int = Field(ge=0)
    error_count: int = Field(ge=0)
    warning_count: int = Field(ge=0)
    issues: list[GeometryIssue] = Field(default_factory=list, max_length=1000)


class PlanToolArgs(Schema):
    """LangChain tool input carrying a structured plan payload."""

    plan: dict[str, Any]


class RoomToolArgs(Schema):
    """LangChain tool input for a room-scoped geometry tool."""

    plan: dict[str, Any]
    room_id: str = Field(min_length=1, max_length=128)


class FurnitureToolArgs(Schema):
    """LangChain tool input for a furniture-scoped geometry tool."""

    plan: dict[str, Any]
    furniture_id: str = Field(min_length=1, max_length=128)


class WindowToolArgs(Schema):
    """LangChain tool input for window information with an optional room filter."""

    plan: dict[str, Any]
    room_id: str | None = Field(default=None, min_length=1, max_length=128)

"""Deterministic geometry analysis package."""

from app.geometry.evidence_builder import EvidenceBuilder, compute_plan_hash
from app.geometry.tools import (
    TOOL_CALCULATE_FURNITURE_CLEARANCE,
    TOOL_CALCULATE_ROOM_AREA,
    TOOL_GET_ADJACENT_ROOMS,
    TOOL_GET_ROOM_CONNECTIONS,
    TOOL_GET_ROOM_DIMENSIONS,
    TOOL_GET_WINDOW_INFORMATION,
    TOOL_NAMES,
    TOOL_VALIDATE_PLAN_GEOMETRY,
    calculate_furniture_clearance,
    calculate_room_area,
    get_adjacent_rooms,
    get_room_connections,
    get_room_dimensions,
    get_window_information,
    validate_plan_geometry,
)

__all__ = [
    "TOOL_CALCULATE_FURNITURE_CLEARANCE",
    "TOOL_CALCULATE_ROOM_AREA",
    "TOOL_GET_ADJACENT_ROOMS",
    "TOOL_GET_ROOM_CONNECTIONS",
    "TOOL_GET_ROOM_DIMENSIONS",
    "TOOL_GET_WINDOW_INFORMATION",
    "TOOL_NAMES",
    "TOOL_VALIDATE_PLAN_GEOMETRY",
    "EvidenceBuilder",
    "calculate_furniture_clearance",
    "calculate_room_area",
    "compute_plan_hash",
    "get_adjacent_rooms",
    "get_room_connections",
    "get_room_dimensions",
    "get_window_information",
    "validate_plan_geometry",
]

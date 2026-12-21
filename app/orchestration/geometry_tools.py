"""LangChain/LangGraph adapters for deterministic geometry tools."""

from __future__ import annotations

from typing import Any

from langchain_core.tools import StructuredTool

from app.geometry import tools
from app.schemas.geometry import (
    FurnitureToolArgs,
    PlanToolArgs,
    RoomToolArgs,
    WindowToolArgs,
)

GEOMETRY_TOOL_NAMES: tuple[str, ...] = tools.TOOL_NAMES


def _get_room_dimensions(plan: dict[str, Any], room_id: str) -> dict[str, Any]:
    """Return a JSON-serializable room dimensions result for a plan dictionary."""
    return tools.get_room_dimensions(plan, room_id).model_dump(mode="json")


def _calculate_room_area(plan: dict[str, Any], room_id: str) -> dict[str, Any]:
    """Return a JSON-serializable room area result for a plan dictionary."""
    return tools.calculate_room_area(plan, room_id).model_dump(mode="json")


def _get_adjacent_rooms(plan: dict[str, Any], room_id: str) -> dict[str, Any]:
    """Return a JSON-serializable adjacency result for a plan dictionary."""
    return tools.get_adjacent_rooms(plan, room_id).model_dump(mode="json")


def _get_room_connections(plan: dict[str, Any], room_id: str) -> dict[str, Any]:
    """Return a JSON-serializable connections result for a plan dictionary."""
    return tools.get_room_connections(plan, room_id).model_dump(mode="json")


def _get_window_information(
    plan: dict[str, Any],
    room_id: str | None = None,
) -> dict[str, Any]:
    """Return a JSON-serializable window information result for a plan dictionary."""
    return tools.get_window_information(plan, room_id).model_dump(mode="json")


def _calculate_furniture_clearance(
    plan: dict[str, Any],
    furniture_id: str,
) -> dict[str, Any]:
    """Return a JSON-serializable furniture clearance result for a plan dictionary."""
    return tools.calculate_furniture_clearance(plan, furniture_id).model_dump(mode="json")


def _validate_plan_geometry(plan: dict[str, Any]) -> dict[str, Any]:
    """Return a JSON-serializable plan validation result for a plan dictionary."""
    return tools.validate_plan_geometry(plan).model_dump(mode="json")


def build_geometry_tools() -> list[StructuredTool]:
    """Return LangChain tools exposing all deterministic geometry operations."""
    return [
        StructuredTool.from_function(
            func=_get_room_dimensions,
            name=tools.TOOL_GET_ROOM_DIMENSIONS,
            description=(
                "Measure a room's axis-aligned width and depth in millimetres from the "
                "structured plan JSON. Returns measurements, evidence IDs, and calculation "
                "details; missing or invalid geometry is flagged instead of estimated."
            ),
            args_schema=RoomToolArgs,
        ),
        StructuredTool.from_function(
            func=_calculate_room_area,
            name=tools.TOOL_CALCULATE_ROOM_AREA,
            description=(
                "Calculate a room's planar floor area in square millimetres from its polygon "
                "in the structured plan JSON. Returns evidence and calculation details; invalid "
                "geometry is flagged instead of estimated."
            ),
            args_schema=RoomToolArgs,
        ),
        StructuredTool.from_function(
            func=_get_adjacent_rooms,
            name=tools.TOOL_GET_ADJACENT_ROOMS,
            description=(
                "List same-level rooms that share a positive-length boundary with a room in "
                "the structured plan JSON, including measured shared boundary lengths in "
                "millimetres and supporting evidence."
            ),
            args_schema=RoomToolArgs,
        ),
        StructuredTool.from_function(
            func=_get_room_connections,
            name=tools.TOOL_GET_ROOM_CONNECTIONS,
            description=(
                "List doors that explicitly connect a room to another space in the structured "
                "plan JSON, reporting other spaces, door widths in millimetres, and evidence."
            ),
            args_schema=RoomToolArgs,
        ),
        StructuredTool.from_function(
            func=_get_window_information,
            name=tools.TOOL_GET_WINDOW_INFORMATION,
            description=(
                "Report windows explicitly declared in the structured plan JSON, optionally "
                "filtered by room_id, with dimensions, orientation, position, missing "
                "attributes, and evidence. Never invents window locations or assumes north."
            ),
            args_schema=WindowToolArgs,
        ),
        StructuredTool.from_function(
            func=_calculate_furniture_clearance,
            name=tools.TOOL_CALCULATE_FURNITURE_CLEARANCE,
            description=(
                "Measure the minimum clearance between a furniture footprint and its room "
                "boundary in millimetres, compare it with required_clearance_mm when present, "
                "and return compliance status plus evidence. Missing requirements are flagged."
            ),
            args_schema=FurnitureToolArgs,
        ),
        StructuredTool.from_function(
            func=_validate_plan_geometry,
            name=tools.TOOL_VALIDATE_PLAN_GEOMETRY,
            description=(
                "Validate the structured plan schema and deterministic geometry consistency: "
                "room polygon validity and overlaps, opening attachment and fit on walls, "
                "furniture containment, and missing orientation or window dimensions."
            ),
            args_schema=PlanToolArgs,
        ),
    ]

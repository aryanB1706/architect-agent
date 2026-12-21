"""Pydantic v2 schemas shared across API, agents, and persistence."""

from app.schemas.brief import (
    UNKNOWN,
    BriefExtraction,
    FurnitureRequirement,
    RoomRequirement,
    StructuredBrief,
)
from app.schemas.findings import (
    AgentFinding,
    ApprovalDecision,
    ApprovalDecisionInput,
    DecisionBatch,
    Recommendation,
)
from app.schemas.plan import (
    AdjacencyRequirement,
    ApartmentConstraint,
    ApartmentConstraints,
    ApartmentLevel,
    ApartmentPlan,
    ClientBrief,
    DoorGeometry,
    FurnitureObject,
    ProjectInfo,
    RoomGeometry,
    WallGeometry,
    WindowGeometry,
)
from app.schemas.review import ErrorBody, ErrorResponse, ReviewResponse
from app.schemas.uncertainty import (
    Uncertainty,
    UncertaintyDraft,
    UncertaintyExtraction,
    UncertaintyReport,
)

__all__ = [
    "UNKNOWN",
    "AdjacencyRequirement",
    "AgentFinding",
    "ApartmentConstraint",
    "ApartmentConstraints",
    "ApartmentLevel",
    "ApartmentPlan",
    "ApprovalDecision",
    "ApprovalDecisionInput",
    "BriefExtraction",
    "ClientBrief",
    "DecisionBatch",
    "DoorGeometry",
    "ErrorBody",
    "ErrorResponse",
    "FurnitureObject",
    "FurnitureRequirement",
    "ProjectInfo",
    "Recommendation",
    "ReviewResponse",
    "RoomGeometry",
    "RoomRequirement",
    "StructuredBrief",
    "Uncertainty",
    "UncertaintyDraft",
    "UncertaintyExtraction",
    "UncertaintyReport",
    "WallGeometry",
    "WindowGeometry",
]

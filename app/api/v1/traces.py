"""Execution trace and event endpoints."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import require_api_key
from app.db.session import get_db
from app.schemas.review import ErrorResponse
from app.schemas.trace import TraceListResponse
from app.services.trace_service import get_review_traces

router = APIRouter(prefix="/reviews", tags=["traces"])


@router.get(
    "/{run_id}/traces",
    response_model=TraceListResponse,
    dependencies=[Depends(require_api_key)],
    responses={
        401: {"model": ErrorResponse, "description": "API key is missing"},
        403: {"model": ErrorResponse, "description": "API key is invalid"},
        404: {"model": ErrorResponse, "description": "Review run not found"},
        422: {"model": ErrorResponse, "description": "Invalid run identifier"},
    },
)
async def get_review_traces_endpoint(
    run_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> TraceListResponse:
    """Return chronological sanitized execution traces for a review run."""
    return await get_review_traces(session, run_id)

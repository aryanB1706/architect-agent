"""Human decision endpoint for paused review runs."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import require_api_key
from app.db.session import get_db
from app.schemas.findings import DecisionBatch
from app.schemas.review import ErrorResponse, ReviewResponse
from app.services.approval_service import submit_decisions

router = APIRouter(prefix="/reviews", tags=["decisions"])


@router.post(
    "/{run_id}/decisions",
    response_model=ReviewResponse,
    dependencies=[Depends(require_api_key)],
    responses={
        401: {"model": ErrorResponse, "description": "API key is missing"},
        403: {"model": ErrorResponse, "description": "API key is invalid"},
        404: {"model": ErrorResponse, "description": "Review or finding not found"},
        409: {
            "model": ErrorResponse,
            "description": "Review is not awaiting approval or decision conflicts",
        },
        422: {"model": ErrorResponse, "description": "Invalid decision request"},
    },
)
async def submit_decisions_endpoint(
    run_id: UUID,
    batch: DecisionBatch,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> ReviewResponse:
    """Record accepted or rejected decisions for a paused review."""
    return await submit_decisions(session, run_id, batch)

"""Review submission and status endpoints."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

from app.core.config import get_settings
from app.core.errors import ApplicationError
from app.core.security import require_api_key
from app.db.session import get_db
from app.schemas.plan import ApartmentPlan
from app.schemas.review import ErrorResponse, ReviewResponse
from app.services.review_service import create_review, get_review

router = APIRouter(prefix="/reviews", tags=["reviews"])


@router.post(
    "",
    response_model=ReviewResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_api_key)],
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {"schema": {"$ref": "#/components/schemas/ApartmentPlan"}},
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "properties": {
                            "file": {"type": "string", "format": "binary"},
                        },
                        "required": ["file"],
                    }
                },
            },
        }
    },
    responses={
        202: {"description": "Review run queued"},
        401: {"model": ErrorResponse, "description": "API key is missing"},
        403: {"model": ErrorResponse, "description": "API key is invalid"},
        413: {"model": ErrorResponse, "description": "Plan exceeds the configured size limit"},
        415: {"model": ErrorResponse, "description": "Unsupported content type"},
        422: {"model": ErrorResponse, "description": "Plan validation failed"},
    },
)
async def create_review_endpoint(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> ReviewResponse:
    """Accept a plan as JSON or as a multipart JSON file and queue a run."""
    plan = await parse_plan_request(request)
    return await create_review(session, plan)


@router.get(
    "/{run_id}",
    response_model=ReviewResponse,
    dependencies=[Depends(require_api_key)],
    responses={
        401: {"model": ErrorResponse, "description": "API key is missing"},
        403: {"model": ErrorResponse, "description": "API key is invalid"},
        404: {"model": ErrorResponse, "description": "Review run not found"},
        422: {"model": ErrorResponse, "description": "Invalid run identifier"},
    },
)
async def get_review_endpoint(
    run_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> ReviewResponse:
    """Return the persisted status and results for a review run."""
    return await get_review(session, run_id)


async def parse_plan_request(request: Request) -> ApartmentPlan:
    """Read and validate a JSON body or an uploaded JSON plan."""
    media_type = request.headers.get("content-type", "").split(";", maxsplit=1)[0].strip().lower()
    max_bytes = get_settings().max_plan_bytes
    if media_type == "application/json":
        content = await read_limited_body(request, max_bytes)
    elif media_type == "multipart/form-data":
        form = await request.form(max_files=1, max_fields=0, max_part_size=max_bytes)
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise ApplicationError(
                "plan_file_required",
                "Upload a JSON plan using the multipart field 'file'",
                422,
            )
        try:
            content = await upload.read(max_bytes + 1)
        except OSError as exc:
            raise ApplicationError(
                "plan_unreadable",
                "The uploaded plan file could not be read; upload it again",
                422,
            ) from exc
        finally:
            await upload.close()
        if len(content) > max_bytes:
            raise ApplicationError(
                "plan_too_large",
                "The uploaded plan exceeds the configured size limit",
                413,
                details={"max_bytes": max_bytes},
            )
    else:
        raise ApplicationError(
            "unsupported_media_type",
            "Content-Type must be application/json or multipart/form-data",
            415,
        )

    try:
        return ApartmentPlan.model_validate_json(content)
    except ValidationError as exc:
        errors: list[dict[str, object]] = [
            {
                "location": [str(part) for part in error["loc"]],
                "type": error["type"],
                "message": error["msg"],
            }
            for error in exc.errors(include_input=False)
        ]
        raise ApplicationError(
            "invalid_plan",
            "The supplied plan is not valid",
            422,
            details=errors,
        ) from exc


async def read_limited_body(request: Request, max_bytes: int) -> bytes:
    """Read request chunks while enforcing the configured plan size limit."""
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > max_bytes:
            raise ApplicationError(
                "plan_too_large",
                "The supplied plan exceeds the configured size limit",
                413,
                details={"max_bytes": max_bytes},
            )
    return bytes(body)

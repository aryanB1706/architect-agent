"""API key authentication and request security helpers."""

from secrets import compare_digest

from fastapi import Depends
from fastapi.security import APIKeyHeader

from app.core.config import get_settings
from app.core.errors import ApplicationError

api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


async def require_api_key(api_key: str | None = Depends(api_key_header)) -> None:
    """Require a valid configured API key on business endpoints."""
    settings = get_settings()
    if not settings.api_key_required:
        return
    if api_key is None:
        raise ApplicationError("missing_api_key", "X-API-Key header is required", 401)
    if not compare_digest(api_key, settings.api_key):
        raise ApplicationError("invalid_api_key", "X-API-Key header is invalid", 403)

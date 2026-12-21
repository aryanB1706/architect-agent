"""Version 1 API router."""

from fastapi import APIRouter

from app.api.v1.approvals import router as decisions_router
from app.api.v1.reviews import router as reviews_router
from app.api.v1.traces import router as traces_router

api_router = APIRouter(prefix="/v1")
api_router.include_router(reviews_router)
api_router.include_router(decisions_router)
api_router.include_router(traces_router)

"""API route registration including health check and repository endpoints."""

from fastapi import APIRouter, Depends

from app.api.routes.analysis import router as analysis_router
from app.api.routes.graph import router as graph_router
from app.api.routes.rag import router as rag_router
from app.api.routes.repository import get_inventory_service, router as repository_router
from app.api.routes.semantic import router as semantic_router
from app.core.config import Settings, get_settings
from app.schemas.rag import RepositoryListResponse
from app.schemas.repository import HealthResponse
from app.services.inventory_service import RepositoryInventoryService

api_router = APIRouter(prefix="/api")


@api_router.get(
    "/health",
    response_model=HealthResponse,
    tags=["Health"],
    summary="Backend health check",
)
def health_check(settings: Settings = Depends(get_settings)) -> HealthResponse:
    """Return service health status and application name."""
    return HealthResponse(status="healthy", application=settings.APP_NAME)


@api_router.get(
    "/repositories",
    response_model=RepositoryListResponse,
    tags=["Repository"],
    summary="List all ingested and persisted repositories",
)
def list_repositories(
    service: RepositoryInventoryService = Depends(get_inventory_service),
) -> RepositoryListResponse:
    """List repositories stored in MongoDB and local storage workspaces."""
    return service.list_repositories()


api_router.include_router(repository_router)
api_router.include_router(analysis_router)
api_router.include_router(graph_router)
api_router.include_router(semantic_router)
api_router.include_router(rag_router)

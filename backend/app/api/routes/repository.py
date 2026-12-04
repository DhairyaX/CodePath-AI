"""Repository ingestion and retrieval API endpoints."""

from fastapi import APIRouter, Depends, status

from app.core.config import Settings, get_settings
from app.schemas.repository import (
    ErrorResponse,
    RepositoryAnalyzeRequest,
    RepositoryInventoryResponse,
)
from app.services.inventory_service import RepositoryInventoryService

router = APIRouter(prefix="/repository", tags=["Repository"])


def get_inventory_service(settings: Settings = Depends(get_settings)) -> RepositoryInventoryService:
    """Dependency provider for RepositoryInventoryService."""
    return RepositoryInventoryService(settings=settings)


@router.post(
    "/analyze",
    response_model=RepositoryInventoryResponse,
    status_code=status.HTTP_200_OK,
    summary="Ingest and analyze a public GitHub repository",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid GitHub URL or security violation"},
        403: {"model": ErrorResponse, "description": "Private or inaccessible repository"},
        404: {"model": ErrorResponse, "description": "Repository not found"},
        413: {"model": ErrorResponse, "description": "Repository exceeds size limit"},
        422: {"model": ErrorResponse, "description": "Empty repository, no Python files, or invalid archive"},
        429: {"model": ErrorResponse, "description": "GitHub API rate limit exceeded"},
        502: {"model": ErrorResponse, "description": "GitHub network or download failure"},
        504: {"model": ErrorResponse, "description": "GitHub request timed out"},
    },
)
def analyze_repository(
    payload: RepositoryAnalyzeRequest,
    service: RepositoryInventoryService = Depends(get_inventory_service),
) -> RepositoryInventoryResponse:
    """Validate a public GitHub URL, fetch its source archive, and return its Python inventory."""
    return service.ingest_repository(payload.repository_url)


@router.get(
    "/{repository_id}",
    response_model=RepositoryInventoryResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve a previously ingested repository inventory",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid repository identifier"},
        404: {"model": ErrorResponse, "description": "Repository manifest not found"},
        500: {"model": ErrorResponse, "description": "Stored manifest corrupted or unreadable"},
    },
)
def get_repository(
    repository_id: str,
    service: RepositoryInventoryService = Depends(get_inventory_service),
) -> RepositoryInventoryResponse:
    """Load and return a persisted repository inventory manifest by repository ID."""
    return service.get_repository_inventory(repository_id)

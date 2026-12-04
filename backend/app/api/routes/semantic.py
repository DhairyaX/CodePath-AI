"""Phase 4 semantic indexing and vector search API endpoints."""

from fastapi import APIRouter, Depends, Query, status

from app.core.config import Settings, get_settings
from app.schemas.repository import ErrorResponse
from app.schemas.semantic import (
    IndexedChunksPageResponse,
    IndexingSummaryResponse,
    SemanticSearchRequest,
    SemanticSearchResponse,
)
from app.services.indexing_service import SemanticIndexingService
from app.services.search_service import SemanticSearchService

router = APIRouter(prefix="/repository", tags=["Semantic Indexing & Search"])


def get_indexing_service(
    settings: Settings = Depends(get_settings),
) -> SemanticIndexingService:
    """Dependency provider for SemanticIndexingService."""
    return SemanticIndexingService(settings=settings)


def get_search_service(
    settings: Settings = Depends(get_settings),
) -> SemanticSearchService:
    """Dependency provider for SemanticSearchService."""
    return SemanticSearchService(settings=settings)


@router.post(
    "/{repository_id}/index-code",
    response_model=IndexingSummaryResponse,
    status_code=status.HTTP_200_OK,
    summary="Chunk, embed, and index repository Python code in MongoDB Atlas",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid repository ID"},
        404: {"model": ErrorResponse, "description": "Repository or AST analysis not found"},
        422: {"model": ErrorResponse, "description": "No usable Python chunks or dimension mismatch"},
        429: {"model": ErrorResponse, "description": "Gemini API rate limit exceeded"},
        502: {"model": ErrorResponse, "description": "Gemini Embeddings API error"},
        503: {"model": ErrorResponse, "description": "Gemini or MongoDB not configured / unavailable"},
    },
)
def index_repository_code(
    repository_id: str,
    service: SemanticIndexingService = Depends(get_indexing_service),
) -> IndexingSummaryResponse:
    """Extract AST-guided code chunks, compute Gemini embeddings, and store in MongoDB Atlas."""
    return service.index_repository(repository_id)


@router.get(
    "/{repository_id}/index-status",
    response_model=IndexingSummaryResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve semantic indexing status and statistics for a repository",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid repository ID"},
        404: {"model": ErrorResponse, "description": "Repository or index status not found"},
    },
)
def get_repository_index_status(
    repository_id: str,
    service: SemanticIndexingService = Depends(get_indexing_service),
) -> IndexingSummaryResponse:
    """Return the latest persisted semantic indexing summary for repository_id."""
    return service.get_index_status(repository_id)


@router.post(
    "/{repository_id}/search",
    response_model=SemanticSearchResponse,
    status_code=status.HTTP_200_OK,
    summary="Run natural-language semantic search over an indexed repository",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid query or top_k parameter"},
        404: {"model": ErrorResponse, "description": "Repository not found"},
        422: {"model": ErrorResponse, "description": "Embedding dimension mismatch"},
        429: {"model": ErrorResponse, "description": "Gemini API rate limit exceeded"},
        502: {"model": ErrorResponse, "description": "Gemini Embeddings API error"},
        503: {"model": ErrorResponse, "description": "Vector index missing or DB/Gemini unavailable"},
    },
)
def search_repository_code(
    repository_id: str,
    payload: SemanticSearchRequest,
    service: SemanticSearchService = Depends(get_search_service),
) -> SemanticSearchResponse:
    """Embed a natural-language query and retrieve ranked matching chunks via MongoDB Atlas Vector Search."""
    return service.search(repository_id, query=payload.query, top_k=payload.top_k)


@router.get(
    "/{repository_id}/indexed-chunks",
    response_model=IndexedChunksPageResponse,
    status_code=status.HTTP_200_OK,
    summary="List paginated indexed code chunk metadata for a repository",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid repository ID or pagination"},
        404: {"model": ErrorResponse, "description": "Repository not found"},
        503: {"model": ErrorResponse, "description": "MongoDB not configured or unavailable"},
    },
)
def list_repository_indexed_chunks(
    repository_id: str,
    page: int = Query(default=1, ge=1, description="1-based page number"),
    page_size: int = Query(default=20, ge=1, le=100, description="Number of chunks per page"),
    service: SemanticIndexingService = Depends(get_indexing_service),
) -> IndexedChunksPageResponse:
    """Return paginated chunk metadata stored in MongoDB for repository_id."""
    return service.list_indexed_chunks(repository_id, page=page, page_size=page_size)

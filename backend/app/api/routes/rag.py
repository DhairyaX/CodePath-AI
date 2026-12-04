"""Phase 5 dependency-aware RAG, execution path explanation, and onboarding API endpoints."""

from fastapi import APIRouter, Depends, Query, status

from app.core.config import Settings, get_settings
from app.schemas.rag import (
    AskRepositoryRequest,
    AskRepositoryResponse,
    ExplainPathRequest,
    ExplainPathResponse,
    OnboardingResponse,
)
from app.schemas.repository import ErrorResponse
from app.services.rag_service import RAGService

router = APIRouter(prefix="/repository", tags=["RAG & Onboarding"])


def get_rag_service(settings: Settings = Depends(get_settings)) -> RAGService:
    """Dependency provider for RAGService."""
    return RAGService(settings=settings)


@router.post(
    "/{repository_id}/ask",
    response_model=AskRepositoryResponse,
    status_code=status.HTTP_200_OK,
    summary="Ask a natural-language question grounded in vector search and NetworkX graph context",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid repository ID or question"},
        404: {"model": ErrorResponse, "description": "Repository or dependency graph not found"},
        429: {"model": ErrorResponse, "description": "Gemini API rate limit exceeded"},
        502: {"model": ErrorResponse, "description": "Gemini generation error"},
        503: {"model": ErrorResponse, "description": "Vector index missing or Gemini/MongoDB unavailable"},
    },
)
def ask_repository(
    repository_id: str,
    payload: AskRepositoryRequest,
    service: RAGService = Depends(get_rag_service),
) -> AskRepositoryResponse:
    """Execute dependency-aware RAG using Atlas Vector Search, NetworkX BFS, and Gemini 2.5 Flash."""
    return service.ask_repository(
        repository_id, question=payload.question, top_k=payload.top_k
    )


@router.post(
    "/{repository_id}/explain-path",
    response_model=ExplainPathResponse,
    status_code=status.HTTP_200_OK,
    summary="Trace and explain the shortest structural call path between two callable nodes",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid source or target node ID"},
        404: {"model": ErrorResponse, "description": "Repository, graph, or node not found"},
        429: {"model": ErrorResponse, "description": "Gemini API rate limit exceeded"},
        502: {"model": ErrorResponse, "description": "Gemini generation error"},
        503: {"model": ErrorResponse, "description": "Gemini not configured"},
    },
)
def explain_execution_path(
    repository_id: str,
    payload: ExplainPathRequest,
    service: RAGService = Depends(get_rag_service),
) -> ExplainPathResponse:
    """Compute shortest call path via NetworkX and generate a step-by-step Gemini trace."""
    return service.explain_path(
        repository_id, source=payload.source, target=payload.target
    )


@router.get(
    "/{repository_id}/onboarding",
    response_model=OnboardingResponse,
    status_code=status.HTTP_200_OK,
    summary="Generate or retrieve a structured Developer Onboarding Guide for a repository",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid repository ID"},
        404: {"model": ErrorResponse, "description": "Repository, AST analysis, or graph not found"},
        429: {"model": ErrorResponse, "description": "Gemini API rate limit exceeded"},
        502: {"model": ErrorResponse, "description": "Gemini generation error"},
        503: {"model": ErrorResponse, "description": "Gemini not configured"},
    },
)
def get_repository_onboarding(
    repository_id: str,
    refresh: bool = Query(default=False, description="Force regenerating the onboarding guide"),
    service: RAGService = Depends(get_rag_service),
) -> OnboardingResponse:
    """Combine AST stats, NetworkX hub modules, and Gemini 2.5 Flash into an onboarding guide."""
    return service.generate_onboarding(repository_id, refresh=refresh)

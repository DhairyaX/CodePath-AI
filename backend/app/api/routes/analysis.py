"""AST static code analysis API endpoints."""

from fastapi import APIRouter, Depends, Query, status

from app.core.config import Settings, get_settings
from app.schemas.ast_analysis import ModuleAnalysis, RepositoryAnalysisResponse
from app.schemas.repository import ErrorResponse
from app.services.ast_service import ASTAnalysisService

router = APIRouter(prefix="/repository", tags=["AST Analysis"])


def get_ast_analysis_service(
    settings: Settings = Depends(get_settings),
) -> ASTAnalysisService:
    """Dependency provider for ASTAnalysisService."""
    return ASTAnalysisService(settings=settings)


@router.post(
    "/{repository_id}/analyze-code",
    response_model=RepositoryAnalysisResponse,
    status_code=status.HTTP_200_OK,
    summary="Run Python AST static analysis on an ingested repository",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid repository identifier"},
        404: {"model": ErrorResponse, "description": "Ingested repository not found"},
        500: {"model": ErrorResponse, "description": "Stored manifest corrupted or internal error"},
    },
)
def analyze_repository_code(
    repository_id: str,
    service: ASTAnalysisService = Depends(get_ast_analysis_service),
) -> RepositoryAnalysisResponse:
    """Parse discovered Python files using Python AST and persist the structural analysis report."""
    return service.analyze_repository(repository_id)


@router.get(
    "/{repository_id}/analysis",
    response_model=RepositoryAnalysisResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve persisted AST analysis report for a repository",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid repository identifier"},
        404: {"model": ErrorResponse, "description": "Repository or AST analysis report not found"},
        500: {"model": ErrorResponse, "description": "Stored analysis report corrupted"},
    },
)
def get_repository_analysis(
    repository_id: str,
    service: ASTAnalysisService = Depends(get_ast_analysis_service),
) -> RepositoryAnalysisResponse:
    """Load and return the previously generated AST analysis JSON report."""
    return service.get_repository_analysis(repository_id)


@router.get(
    "/{repository_id}/analysis/file",
    response_model=ModuleAnalysis,
    status_code=status.HTTP_200_OK,
    summary="Retrieve AST structural analysis for a single Python file",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid repository ID or unsafe file path"},
        404: {"model": ErrorResponse, "description": "Repository, analysis report, or file not found"},
        500: {"model": ErrorResponse, "description": "Stored analysis report corrupted"},
    },
)
def get_repository_file_analysis(
    repository_id: str,
    path: str = Query(
        ...,
        min_length=1,
        description="Repository-relative POSIX path to the Python file (e.g. src/main.py)",
    ),
    service: ASTAnalysisService = Depends(get_ast_analysis_service),
) -> ModuleAnalysis:
    """Return the AST analysis entry for a specific Python file in the analyzed repository."""
    return service.get_file_analysis(repository_id, path)

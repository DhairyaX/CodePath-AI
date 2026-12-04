"""Dependency graph generation, retrieval, and graph query API endpoints."""

from fastapi import APIRouter, Depends, Query, status

from app.core.config import Settings, get_settings
from app.schemas.graph import (
    CircularDependenciesResponse,
    GraphGenerationResponse,
    GraphStatisticsResponse,
    GraphTraversalResponse,
    NodeRelationshipsResponse,
    RepositoryGraphResponse,
    ShortestPathResponse,
)
from app.schemas.repository import ErrorResponse
from app.services.graph_service import GraphService

router = APIRouter(prefix="/repository", tags=["Dependency Graph"])


def get_graph_service(settings: Settings = Depends(get_settings)) -> GraphService:
    """Dependency provider for GraphService."""
    return GraphService(settings=settings)


@router.post(
    "/{repository_id}/analyze-graph",
    response_model=GraphGenerationResponse,
    status_code=status.HTTP_200_OK,
    summary="Build and persist NetworkX dependency graphs from AST analysis",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid repository identifier"},
        404: {"model": ErrorResponse, "description": "Repository or AST analysis report not found"},
        500: {"model": ErrorResponse, "description": "Stored analysis report corrupted"},
    },
)
def analyze_repository_graph(
    repository_id: str,
    service: GraphService = Depends(get_graph_service),
) -> GraphGenerationResponse:
    """Construct dependency, call, structure, and inheritance graphs from Phase 2 AST output."""
    return service.generate_graph(repository_id)


@router.get(
    "/{repository_id}/graph",
    response_model=RepositoryGraphResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve the complete persisted dependency graph JSON",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid repository identifier"},
        404: {"model": ErrorResponse, "description": "Repository or dependency graph not found"},
        500: {"model": ErrorResponse, "description": "Stored graph JSON corrupted"},
    },
)
def get_repository_graph(
    repository_id: str,
    service: GraphService = Depends(get_graph_service),
) -> RepositoryGraphResponse:
    """Return the persisted NetworkX dependency graph without regenerating it."""
    return service.get_graph(repository_id)


@router.get(
    "/{repository_id}/graph/statistics",
    response_model=GraphStatisticsResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve dependency graph statistics and degree insights",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid repository identifier"},
        404: {"model": ErrorResponse, "description": "Repository or dependency graph not found"},
    },
)
def get_repository_graph_statistics(
    repository_id: str,
    service: GraphService = Depends(get_graph_service),
) -> GraphStatisticsResponse:
    """Return node/edge statistics, ranked metrics, and connected component summaries."""
    return service.get_statistics(repository_id)


@router.get(
    "/{repository_id}/graph/traverse",
    response_model=GraphTraversalResponse,
    status_code=status.HTTP_200_OK,
    summary="Traverse the dependency graph using BFS or DFS",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid traversal query parameter"},
        404: {"model": ErrorResponse, "description": "Repository, graph, or start node not found"},
    },
)
def traverse_repository_graph(
    repository_id: str,
    start_node: str = Query(..., min_length=1, description="Starting graph node ID"),
    algorithm: str = Query(default="bfs", description="Traversal algorithm: 'bfs' or 'dfs'"),
    relationship_type: str | None = Query(
        default=None,
        description="Optional relationship filter: imports, calls, contains, or inherits",
    ),
    max_depth: int | None = Query(default=None, ge=0, description="Optional maximum traversal depth"),
    service: GraphService = Depends(get_graph_service),
) -> GraphTraversalResponse:
    """Run BFS or DFS traversal starting from a specific graph node."""
    return service.traverse_graph(
        repository_id,
        start_node=start_node,
        algorithm=algorithm,
        relationship_type=relationship_type,
        max_depth=max_depth,
    )


@router.get(
    "/{repository_id}/graph/shortest-path",
    response_model=ShortestPathResponse,
    status_code=status.HTTP_200_OK,
    summary="Find the shortest structural call path between two callable nodes",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid source or target parameter"},
        404: {"model": ErrorResponse, "description": "Repository, graph, or node not found"},
    },
)
def get_shortest_call_path(
    repository_id: str,
    source: str = Query(..., min_length=1, description="Source callable node ID"),
    target: str = Query(..., min_length=1, description="Target callable node ID"),
    service: GraphService = Depends(get_graph_service),
) -> ShortestPathResponse:
    """Compute the shortest directed path between source and target in the function call graph."""
    return service.find_shortest_path(repository_id, source=source, target=target)


@router.get(
    "/{repository_id}/graph/cycles",
    response_model=CircularDependenciesResponse,
    status_code=status.HTTP_200_OK,
    summary="Detect circular module import dependencies",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid repository identifier"},
        404: {"model": ErrorResponse, "description": "Repository or dependency graph not found"},
    },
)
def get_circular_dependencies(
    repository_id: str,
    service: GraphService = Depends(get_graph_service),
) -> CircularDependenciesResponse:
    """Identify directed import cycles in the module dependency graph."""
    return service.detect_cycles(repository_id)


@router.get(
    "/{repository_id}/graph/node/{node_id:path}",
    response_model=NodeRelationshipsResponse,
    status_code=status.HTTP_200_OK,
    summary="Explore incoming and outgoing relationships for a specific graph node",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid repository identifier"},
        404: {"model": ErrorResponse, "description": "Repository, graph, or node not found"},
    },
)
def get_graph_node_relationships(
    repository_id: str,
    node_id: str,
    service: GraphService = Depends(get_graph_service),
) -> NodeRelationshipsResponse:
    """Return node metadata, incoming/outgoing edges, and adjacent nodes for node_id."""
    return service.get_node_relationships(repository_id, node_id)

"""Pydantic schemas for Phase 3 NetworkX dependency graphs and graph algorithms."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

NodeType = Literal["module", "function", "class", "method"]
EdgeType = Literal["imports", "calls", "contains", "inherits"]
GraphViewName = Literal[
    "unified",
    "repository_structure",
    "module_dependency",
    "function_call",
    "class_inheritance",
]


class GraphNode(BaseModel):
    """Node representing a module, function, class, or method in the repository graph."""

    id: str
    name: str
    node_type: NodeType
    file_path: str
    qualified_name: str
    start_line: int | None = None
    end_line: int | None = None
    docstring: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class GraphEdge(BaseModel):
    """Typed directed relationship between two graph nodes."""

    source: str
    target: str
    edge_type: EdgeType
    confidence: Literal["resolved", "structural"] = "resolved"
    line_number: int | None = None
    source_file: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class UnresolvedImportRecord(BaseModel):
    """External or unresolvable import preserved as metadata."""

    source_file: str
    source_node_id: str
    import_type: Literal["import", "from_import"]
    module: str | None = None
    names: list[str] = Field(default_factory=list)
    level: int = 0
    line_number: int
    reason: str = "external_or_unresolvable"


class UnresolvedCallRecord(BaseModel):
    """Call expression that could not be statically resolved to an internal node."""

    source_file: str
    source_node_id: str
    call_name: str
    qualified_name: str | None = None
    call_type: str
    line_number: int
    reason: str = "no_static_target"


class AmbiguousCallRecord(BaseModel):
    """Call expression matching multiple plausible internal targets."""

    source_file: str
    source_node_id: str
    call_name: str
    qualified_name: str | None = None
    call_type: str
    line_number: int
    candidate_targets: list[str] = Field(default_factory=list)
    reason: str = "multiple_candidate_targets"


class UnresolvedInheritanceRecord(BaseModel):
    """External or unresolvable base class reference preserved outside inheritance edges."""

    source_file: str
    class_node_id: str
    base_expression: str
    reason: str = "external_or_unresolvable"


class GraphStatistics(BaseModel):
    """Counts of nodes, resolved edges, and unresolved/ambiguous metadata."""

    total_nodes: int = 0
    total_edges: int = 0
    module_nodes: int = 0
    function_nodes: int = 0
    class_nodes: int = 0
    method_nodes: int = 0
    import_edges: int = 0
    call_edges: int = 0
    inheritance_edges: int = 0
    containment_edges: int = 0
    resolved_imports: int = 0
    unresolved_imports: int = 0
    resolved_calls: int = 0
    unresolved_calls: int = 0
    ambiguous_calls: int = 0
    resolved_inheritance: int = 0
    unresolved_inheritance: int = 0


class RankedNodeMetric(BaseModel):
    """Node ranked by a structural graph metric such as degree or method count."""

    node_id: str
    name: str
    file_path: str
    node_type: NodeType
    value: int


class ConnectedComponentsSummary(BaseModel):
    """Weakly connected components summary for directed dependency/call graphs."""

    interpretation: str = "weakly_connected_components"
    component_count: int = 0
    components: list[list[str]] = Field(default_factory=list)


class DependencyInsights(BaseModel):
    """Degree-based dependency and structural insights derived from separate graph views."""

    most_depended_on_modules: list[RankedNodeMetric] = Field(default_factory=list)
    modules_with_most_dependencies: list[RankedNodeMetric] = Field(default_factory=list)
    most_called_functions: list[RankedNodeMetric] = Field(default_factory=list)
    functions_calling_most: list[RankedNodeMetric] = Field(default_factory=list)
    classes_with_most_methods: list[RankedNodeMetric] = Field(default_factory=list)
    classes_with_most_derived_classes: list[RankedNodeMetric] = Field(default_factory=list)
    module_connected_components: ConnectedComponentsSummary = Field(
        default_factory=ConnectedComponentsSummary
    )
    call_connected_components: ConnectedComponentsSummary = Field(
        default_factory=ConnectedComponentsSummary
    )


class SerializedGraphView(BaseModel):
    """NetworkX node-link JSON representation for an individual graph view."""

    directed: bool = True
    multigraph: bool = False
    graph: dict[str, Any] = Field(default_factory=dict)
    nodes: list[dict[str, Any]] = Field(default_factory=list)
    edges: list[dict[str, Any]] = Field(default_factory=list)


class GraphViewsBundle(BaseModel):
    """Collection of distinct NetworkX graph views persisted in dependency_graph.json."""

    repository_structure: SerializedGraphView
    module_dependency: SerializedGraphView
    function_call: SerializedGraphView
    class_inheritance: SerializedGraphView


class RepositoryGraphResponse(BaseModel):
    """Complete persisted dependency graph artifact for an analyzed repository."""

    repository_id: str
    status: Literal["completed"] = "completed"
    generated_at: datetime
    statistics: GraphStatistics
    insights: DependencyInsights
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)
    views: GraphViewsBundle
    unresolved_imports: list[UnresolvedImportRecord] = Field(default_factory=list)
    unresolved_calls: list[UnresolvedCallRecord] = Field(default_factory=list)
    ambiguous_calls: list[AmbiguousCallRecord] = Field(default_factory=list)
    unresolved_inheritance: list[UnresolvedInheritanceRecord] = Field(default_factory=list)


class GraphGenerationResponse(BaseModel):
    """Response returned by POST /api/repository/{repository_id}/analyze-graph."""

    repository_id: str
    status: Literal["completed"] = "completed"
    generated_at: datetime
    node_count: int
    edge_count: int
    statistics: GraphStatistics


class GraphStatisticsResponse(BaseModel):
    """Response returned by GET /api/repository/{repository_id}/graph/statistics."""

    repository_id: str
    generated_at: datetime
    statistics: GraphStatistics
    insights: DependencyInsights


class NodeRelationshipsResponse(BaseModel):
    """Response returned by GET /api/repository/{repository_id}/graph/node/{node_id}."""

    repository_id: str
    node: GraphNode
    incoming_edges: list[GraphEdge] = Field(default_factory=list)
    outgoing_edges: list[GraphEdge] = Field(default_factory=list)
    related_nodes: list[GraphNode] = Field(default_factory=list)
    unresolved_calls: list[UnresolvedCallRecord] = Field(default_factory=list)
    ambiguous_calls: list[AmbiguousCallRecord] = Field(default_factory=list)
    unresolved_imports: list[UnresolvedImportRecord] = Field(default_factory=list)


class GraphTraversalResponse(BaseModel):
    """Response returned by GET /api/repository/{repository_id}/graph/traverse."""

    repository_id: str
    start_node: str
    algorithm: Literal["bfs", "dfs"]
    relationship_type: EdgeType | None = None
    max_depth: int | None = None
    visited_count: int
    visited_nodes: list[GraphNode] = Field(default_factory=list)
    traversed_edges: list[GraphEdge] = Field(default_factory=list)
    depths: dict[str, int] = Field(default_factory=dict)


class ShortestPathResponse(BaseModel):
    """Response returned by GET /api/repository/{repository_id}/graph/shortest-path."""

    repository_id: str
    source: str
    target: str
    path_exists: bool
    length: int = 0
    path: list[str] = Field(default_factory=list)
    nodes: list[GraphNode] = Field(default_factory=list)
    note: str = (
        "Represents a static structural path in the resolved function call graph; "
        "does not guarantee runtime execution."
    )


class ModuleCycle(BaseModel):
    """Single detected circular import dependency between repository modules."""

    length: int
    modules: list[str]


class CircularDependenciesResponse(BaseModel):
    """Response returned by GET /api/repository/{repository_id}/graph/cycles."""

    repository_id: str
    is_acyclic: bool
    has_cycles: bool
    cycle_count: int
    cycles: list[ModuleCycle] = Field(default_factory=list)

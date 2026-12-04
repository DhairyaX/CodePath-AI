"""Pydantic schemas for Phase 5 RAG, execution path explanation, onboarding, and repository listing."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RepositoryListItem(BaseModel):
    """Summary metadata for a repository listed from MongoDB or local workspace."""

    repository_id: str
    repo_name: str
    owner: str
    github_url: str
    total_python_files: int = Field(..., ge=0)
    status: str = "completed"
    created_at: datetime
    has_ast_analysis: bool = False
    has_dependency_graph: bool = False
    has_semantic_index: bool = False


class RepositoryListResponse(BaseModel):
    """Response payload for GET /api/repositories."""

    repositories: list[RepositoryListItem] = Field(default_factory=list)
    total: int = Field(..., ge=0)


class AskRepositoryRequest(BaseModel):
    """Request payload for dependency-aware RAG Q&A."""

    model_config = ConfigDict(str_strip_whitespace=True)

    question: str = Field(..., min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=20)

    @field_validator("question")
    @classmethod
    def _validate_question(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("Question must not be empty.")
        return value.strip()


class CodeCitation(BaseModel):
    """Source code chunk retrieved and cited in an AI explanation."""

    chunk_id: str
    file_path: str
    chunk_type: str
    symbol_name: str
    qualified_name: str
    start_line: int = Field(..., ge=1)
    end_line: int = Field(..., ge=1)
    code: str
    docstring: str | None = None
    similarity_score: float


class StructuralContextNode(BaseModel):
    """Graph node included in the BFS structural neighborhood context."""

    id: str
    name: str
    node_type: str
    file_path: str
    qualified_name: str
    is_seed: bool = False


class StructuralContextEdge(BaseModel):
    """Graph edge connecting nodes within the BFS structural neighborhood."""

    source: str
    target: str
    edge_type: str
    line_number: int | None = None


class StructuralContext(BaseModel):
    """Subgraph context extracted via BFS around retrieved vector search hits."""

    nodes: list[StructuralContextNode] = Field(default_factory=list)
    edges: list[StructuralContextEdge] = Field(default_factory=list)


class AskRepositoryResponse(BaseModel):
    """Response payload for POST /api/repository/{repository_id}/ask."""

    repository_id: str
    question: str
    answer: str
    citations: list[CodeCitation] = Field(default_factory=list)
    structural_context: StructuralContext = Field(default_factory=StructuralContext)
    mermaid_diagram: str


class ExplainPathRequest(BaseModel):
    """Request payload for tracing and explaining a structural call path."""

    model_config = ConfigDict(str_strip_whitespace=True)

    source: str = Field(..., min_length=1)
    target: str = Field(..., min_length=1)


class PathStepSnippet(BaseModel):
    """Code snippet and metadata for one hop along a shortest call path."""

    node_id: str
    name: str
    node_type: str
    file_path: str
    qualified_name: str
    start_line: int | None = None
    end_line: int | None = None
    code: str = ""


class ExplainPathResponse(BaseModel):
    """Response payload for POST /api/repository/{repository_id}/explain-path."""

    repository_id: str
    source: str
    target: str
    path_exists: bool
    length: int = 0
    path: list[str] = Field(default_factory=list)
    steps: list[PathStepSnippet] = Field(default_factory=list)
    explanation: str
    mermaid_diagram: str


class OnboardingHubModule(BaseModel):
    """Core module summary surfaced in the developer onboarding guide."""

    file_path: str
    module_name: str
    incoming_imports: int = 0
    outgoing_imports: int = 0
    docstring: str | None = None


class OnboardingResponse(BaseModel):
    """Response payload for GET /api/repository/{repository_id}/onboarding."""

    repository_id: str
    repository_name: str
    owner: str
    github_url: str
    generated_at: datetime
    guide_markdown: str
    mermaid_diagram: str
    key_modules: list[OnboardingHubModule] = Field(default_factory=list)
    statistics: dict[str, Any] = Field(default_factory=dict)
    status: Literal["completed"] = "completed"

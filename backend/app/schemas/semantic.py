"""Pydantic schemas for Phase 4 code chunking, indexing, and semantic search."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ChunkType = Literal["function", "async_function", "class", "method", "module"]


class CodeChunk(BaseModel):
    """AST-aligned Python code chunk prepared for embedding and vector indexing."""

    chunk_id: str
    repository_id: str
    repository_name: str
    file_path: str
    chunk_type: ChunkType
    symbol_name: str
    qualified_name: str
    start_line: int = Field(..., ge=1)
    end_line: int = Field(..., ge=1)
    code: str
    docstring: str | None = None
    imports: list[str] = Field(default_factory=list)
    content_hash: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class IndexingSummaryResponse(BaseModel):
    """Status and counters for a repository's semantic indexing run."""

    repository_id: str
    repository_name: str
    status: Literal["completed", "completed_with_errors", "failed"]
    total_python_files: int = Field(..., ge=0)
    total_chunks_generated: int = Field(..., ge=0)
    chunks_embedded: int = Field(..., ge=0)
    chunks_stored: int = Field(..., ge=0)
    chunks_skipped_unchanged: int = Field(..., ge=0)
    chunks_failed: int = Field(..., ge=0)
    embedding_model: str
    embedding_dimensions: int = Field(..., ge=1)
    indexed_at: datetime
    errors: list[str] = Field(default_factory=list)


class SemanticSearchRequest(BaseModel):
    """Request body for natural-language semantic code search."""

    model_config = ConfigDict(str_strip_whitespace=True)

    query: str = Field(..., min_length=1, max_length=2000)
    top_k: int | None = Field(default=None, ge=1, le=50)

    @field_validator("query")
    @classmethod
    def _validate_query_non_empty(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("Search query must not be empty.")
        return value.strip()


class SemanticSearchResultItem(BaseModel):
    """Single ranked code chunk returned from MongoDB Atlas Vector Search."""

    chunk_id: str
    repository_id: str
    file_path: str
    chunk_type: ChunkType | str
    symbol_name: str
    qualified_name: str
    start_line: int = Field(..., ge=1)
    end_line: int = Field(..., ge=1)
    code: str
    docstring: str | None = None
    similarity_score: float


class SemanticSearchResponse(BaseModel):
    """Response payload for POST /api/repository/{repository_id}/search."""

    repository_id: str
    query: str
    top_k: int = Field(..., ge=1)
    results: list[SemanticSearchResultItem] = Field(default_factory=list)
    total_results: int = Field(..., ge=0)
    message: str | None = None


class IndexedChunkMetadata(BaseModel):
    """Stored chunk metadata returned by paginated listing (without raw embedding vector)."""

    chunk_id: str
    repository_id: str
    repository_name: str
    file_path: str
    chunk_type: str
    symbol_name: str
    qualified_name: str
    start_line: int = Field(..., ge=1)
    end_line: int = Field(..., ge=1)
    docstring: str | None = None
    content_hash: str
    embedding_model: str
    updated_at: datetime


class IndexedChunksPageResponse(BaseModel):
    """Paginated response for GET /api/repository/{repository_id}/indexed-chunks."""

    repository_id: str
    page: int = Field(..., ge=1)
    page_size: int = Field(..., ge=1)
    total_chunks: int = Field(..., ge=0)
    total_pages: int = Field(..., ge=0)
    items: list[IndexedChunkMetadata] = Field(default_factory=list)

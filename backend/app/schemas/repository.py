"""Pydantic schemas for repository ingestion, inventory, and API responses."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RepositoryAnalyzeRequest(BaseModel):
    """Request payload for initiating GitHub repository ingestion."""

    model_config = ConfigDict(str_strip_whitespace=True)

    repository_url: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="Public HTTPS GitHub repository URL (e.g. https://github.com/psf/requests)",
        examples=["https://github.com/psf/requests"],
    )

    @field_validator("repository_url")
    @classmethod
    def _validate_non_empty(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("repository_url must not be empty.")
        return value.strip()


class RepositoryMetadata(BaseModel):
    """Core metadata identifying an ingested GitHub repository."""

    id: str = Field(..., description="Unique identifier assigned to this repository ingestion")
    name: str = Field(..., description="Repository name")
    owner: str = Field(..., description="GitHub repository owner or organization")
    url: str = Field(..., description="Canonical HTTPS GitHub repository URL")
    default_branch: str = Field(..., description="Default branch retrieved from GitHub")
    ingested_at: datetime = Field(..., description="UTC timestamp when ingestion completed")
    status: Literal["completed"] = Field(default="completed", description="Ingestion status")


class RepositoryStatistics(BaseModel):
    """Summary file statistics for an ingested repository."""

    total_files: int = Field(..., ge=0, description="Total number of discovered non-ignored files")
    python_files: int = Field(..., ge=0, description="Total number of discovered Python (.py) files")
    total_python_size_bytes: int = Field(
        ...,
        ge=0,
        description="Combined byte size of all discovered Python (.py) files",
    )


class PythonFileInfo(BaseModel):
    """Metadata describing a discovered Python source file."""

    path: str = Field(..., description="Relative POSIX path within the repository")
    name: str = Field(..., description="Python file name")
    size: int = Field(..., ge=0, description="File size in bytes")


class RepositoryInventoryResponse(BaseModel):
    """Complete repository inventory returned by analysis and retrieval endpoints."""

    repository: RepositoryMetadata
    statistics: RepositoryStatistics
    python_files: list[PythonFileInfo]
    directory_structure: dict[str, Any]
    ingestion_status: Literal["completed"] = "completed"


class HealthResponse(BaseModel):
    """Backend health check response."""

    status: Literal["healthy"] = "healthy"
    application: str


class ErrorDetail(BaseModel):
    """Structured error detail payload."""

    code: str
    message: str


class ErrorResponse(BaseModel):
    """Standardized error response envelope."""

    error: ErrorDetail

"""Application domain exceptions and HTTP error mapping."""


class CodePathError(Exception):
    """Base exception for all expected application errors."""

    status_code: int = 500
    error_code: str = "internal_error"

    def __init__(self, message: str, *, status_code: int | None = None, error_code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code
        if error_code is not None:
            self.error_code = error_code


class InvalidRepositoryURLError(CodePathError):
    """Raised when the supplied GitHub repository URL is invalid or unsupported."""

    status_code = 400
    error_code = "invalid_repository_url"


class InvalidRepositoryIdError(CodePathError):
    """Raised when a repository identifier has an invalid or unsafe format."""

    status_code = 400
    error_code = "invalid_repository_id"


class RepositoryNotFoundError(CodePathError):
    """Raised when a GitHub repository or local repository manifest cannot be found."""

    status_code = 404
    error_code = "repository_not_found"


class RepositoryAccessDeniedError(CodePathError):
    """Raised when a GitHub repository is private or access is forbidden."""

    status_code = 403
    error_code = "repository_access_denied"


class GitHubRateLimitError(CodePathError):
    """Raised when the GitHub API rate limit is exceeded."""

    status_code = 429
    error_code = "github_rate_limit_exceeded"


class RepositoryTooLargeError(CodePathError):
    """Raised when a repository exceeds the configured download or extraction size limit."""

    status_code = 413
    error_code = "repository_too_large"


class EmptyRepositoryError(CodePathError):
    """Raised when a repository or its archive contains no files."""

    status_code = 422
    error_code = "empty_repository"


class NoPythonFilesError(CodePathError):
    """Raised when a repository does not contain any Python (.py) source files."""

    status_code = 422
    error_code = "no_python_files"


class NetworkConnectionError(CodePathError):
    """Raised when a network failure prevents communicating with GitHub."""

    status_code = 502
    error_code = "network_connection_error"


class RequestTimeoutError(CodePathError):
    """Raised when a request to GitHub times out."""

    status_code = 504
    error_code = "request_timeout"


class ArchiveDownloadError(CodePathError):
    """Raised when downloading the repository ZIP archive fails."""

    status_code = 502
    error_code = "archive_download_failed"


class InvalidArchiveError(CodePathError):
    """Raised when a downloaded ZIP archive is malformed or unreadable."""

    status_code = 422
    error_code = "invalid_archive"


class ArchiveSecurityError(CodePathError):
    """Raised when a ZIP archive violates extraction security constraints."""

    status_code = 400
    error_code = "archive_security_violation"


class ManifestCorruptedError(CodePathError):
    """Raised when a stored repository inventory manifest cannot be parsed."""

    status_code = 500
    error_code = "manifest_corrupted"


class AnalysisNotFoundError(CodePathError):
    """Raised when AST analysis has not yet been performed for a repository."""

    status_code = 404
    error_code = "analysis_not_found"


class AnalysisFileNotFoundError(CodePathError):
    """Raised when a requested file path is not present in the AST analysis report."""

    status_code = 404
    error_code = "analysis_file_not_found"


class InvalidFilePathError(CodePathError):
    """Raised when a requested repository file path is invalid or unsafe."""

    status_code = 400
    error_code = "invalid_file_path"


class AnalysisCorruptedError(CodePathError):
    """Raised when a stored AST analysis report cannot be parsed."""

    status_code = 500
    error_code = "analysis_corrupted"


class GraphNotFoundError(CodePathError):
    """Raised when a dependency graph has not yet been generated for a repository."""

    status_code = 404
    error_code = "graph_not_found"


class GraphCorruptedError(CodePathError):
    """Raised when a persisted dependency graph JSON cannot be parsed."""

    status_code = 500
    error_code = "graph_corrupted"


class GraphNodeNotFoundError(CodePathError):
    """Raised when a requested node ID does not exist in the dependency graph."""

    status_code = 404
    error_code = "graph_node_not_found"


class InvalidGraphQueryError(CodePathError):
    """Raised when a graph traversal or shortest-path query parameter is invalid."""

    status_code = 400
    error_code = "invalid_graph_query"


class EmbeddingConfigurationError(CodePathError):
    """Raised when Gemini embedding credentials or model settings are missing or invalid."""

    status_code = 503
    error_code = "embedding_configuration_error"


class EmbeddingAPIError(CodePathError):
    """Raised when the Gemini Embeddings API fails or times out."""

    status_code = 502
    error_code = "embedding_api_error"


class EmbeddingRateLimitError(CodePathError):
    """Raised when the Gemini Embeddings API rate limit is exceeded."""

    status_code = 429
    error_code = "embedding_rate_limit_exceeded"


class EmbeddingDimensionMismatchError(CodePathError):
    """Raised when an embedding vector length does not match configured dimensions."""

    status_code = 422
    error_code = "embedding_dimension_mismatch"


class DatabaseConfigurationError(CodePathError):
    """Raised when MongoDB connection settings are missing or invalid."""

    status_code = 503
    error_code = "database_configuration_error"


class DatabaseConnectionError(CodePathError):
    """Raised when connecting to or querying MongoDB Atlas fails."""

    status_code = 503
    error_code = "database_connection_error"


class VectorIndexNotFoundError(CodePathError):
    """Raised when the configured MongoDB Atlas Vector Search index is missing or invalid."""

    status_code = 503
    error_code = "vector_index_not_found"


class InvalidSearchQueryError(CodePathError):
    """Raised when a semantic search query or top_k parameter is invalid."""

    status_code = 400
    error_code = "invalid_search_query"


class IndexStatusNotFoundError(CodePathError):
    """Raised when semantic indexing has not yet been performed for a repository."""

    status_code = 404
    error_code = "index_status_not_found"


class GenerationAPIError(CodePathError):
    """Raised when Gemini explanation generation fails."""

    status_code = 502
    error_code = "generation_api_error"


class GenerationRateLimitError(CodePathError):
    """Raised when Gemini generation rate limit is exceeded."""

    status_code = 429
    error_code = "generation_rate_limit_exceeded"

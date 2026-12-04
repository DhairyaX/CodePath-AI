"""Application configuration powered by Pydantic Settings."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Configuration settings loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    APP_NAME: str = "CodePath AI"
    APP_VERSION: str = "0.1.0"
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"

    GITHUB_TOKEN: SecretStr | None = None
    GITHUB_API_BASE_URL: str = "https://api.github.com"

    MAX_REPOSITORY_SIZE_MB: int = Field(default=100, ge=1, le=2048)
    MAX_EXTRACTED_FILES: int = Field(default=20000, ge=1)
    REQUEST_TIMEOUT: float = Field(default=30.0, gt=0)

    REPOSITORY_STORAGE_PATH: str = "../storage/repositories"

    # Phase 4: Gemini Embeddings & Code Chunking
    GEMINI_API_KEY: SecretStr | None = None
    GEMINI_EMBEDDING_MODEL: str = "gemini-embedding-001"
    EMBEDDING_DIMENSIONS: int = Field(default=768, ge=1, le=3072)
    EMBEDDING_BATCH_SIZE: int = Field(default=20, ge=1, le=100)
    EMBEDDING_MAX_RETRIES: int = Field(default=3, ge=0, le=10)
    EMBEDDING_REQUEST_TIMEOUT: float = Field(default=30.0, gt=0)
    CHUNK_MAX_CHARS: int = Field(default=6000, ge=500)
    CHUNK_OVERLAP_LINES: int = Field(default=5, ge=0)

    # Phase 4: MongoDB Atlas & Vector Search
    MONGODB_URI: SecretStr | None = None
    MONGODB_DATABASE: str = "codepath_ai"
    MONGODB_COLLECTION: str = "code_chunks"
    MONGODB_VECTOR_INDEX: str = "code_chunks_vector_index"
    DEFAULT_SEARCH_TOP_K: int = Field(default=5, ge=1, le=50)
    MAX_SEARCH_TOP_K: int = Field(default=50, ge=1, le=100)

    # Phase 5: Gemini Generation & State Persistence
    GEMINI_GENERATION_MODEL: str = "gemini-2.5-flash"
    GEMINI_GENERATION_TIMEOUT: float = Field(default=60.0, gt=0)
    MONGODB_REPOSITORIES_COLLECTION: str = "repositories"
    MONGODB_AST_COLLECTION: str = "ast_reports"
    MONGODB_GRAPHS_COLLECTION: str = "dependency_graphs"

    # Phase 6: CORS Settings for Frontend
    CORS_ALLOW_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173"
    CORS_ALLOW_ORIGIN_REGEX: str = r"https://.*\.vercel\.app"

    @field_validator("GITHUB_TOKEN", "GEMINI_API_KEY", "MONGODB_URI", mode="before")
    @classmethod
    def _empty_token_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def max_repository_size_bytes(self) -> int:
        """Maximum allowed repository size in bytes."""
        return self.MAX_REPOSITORY_SIZE_MB * 1024 * 1024

    def get_storage_dir(self) -> Path:
        """Resolve and ensure the repository storage directory exists."""
        raw_path = Path(self.REPOSITORY_STORAGE_PATH)
        resolved = raw_path if raw_path.is_absolute() else (BACKEND_DIR / raw_path)
        resolved = resolved.resolve()
        resolved.mkdir(parents=True, exist_ok=True)
        return resolved


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()

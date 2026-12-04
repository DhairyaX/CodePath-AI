"""Orchestration service for Phase 4 semantic code indexing."""

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from app.core.config import Settings
from app.core.exceptions import (
    EmbeddingAPIError,
    EmbeddingConfigurationError,
    EmbeddingDimensionMismatchError,
    EmbeddingRateLimitError,
    IndexStatusNotFoundError,
    InvalidRepositoryIdError,
)
from app.core.logging import get_logger
from app.schemas.semantic import (
    CodeChunk,
    IndexedChunksPageResponse,
    IndexingSummaryResponse,
)
from app.services.ast_service import ASTAnalysisService
from app.services.chunking_service import CodeChunkingService
from app.services.embedding_service import GeminiEmbeddingService
from app.services.inventory_service import (
    RepositoryInventoryService,
    validate_repository_id,
)
from app.services.vector_store_service import MongoVectorStoreService

logger = get_logger(__name__)


class SemanticIndexingService:
    """Coordinates chunking, Gemini embedding generation, and MongoDB Atlas storage."""

    INDEX_STATUS_FILENAME = "index_status.json"
    SOURCE_DIRNAME = "source"

    def __init__(
        self,
        settings: Settings,
        *,
        inventory_service: RepositoryInventoryService | None = None,
        ast_service: ASTAnalysisService | None = None,
        chunking_service: CodeChunkingService | None = None,
        embedding_service: GeminiEmbeddingService | None = None,
        vector_store: MongoVectorStoreService | None = None,
    ) -> None:
        self._settings = settings
        self._inventory_service = inventory_service or RepositoryInventoryService(settings=settings)
        self._ast_service = ast_service or ASTAnalysisService(
            settings=settings, inventory_service=self._inventory_service
        )
        self._chunking_service = chunking_service or CodeChunkingService(settings=settings)
        self._embedding_service = embedding_service or GeminiEmbeddingService(settings=settings)
        self._vector_store = vector_store or MongoVectorStoreService(settings=settings)

    def _get_workspace_dir(self, repository_id: str) -> Path:
        validated_id = validate_repository_id(repository_id)
        storage_dir = self._settings.get_storage_dir()
        workspace_dir = (storage_dir / validated_id).resolve()
        if not workspace_dir.is_relative_to(storage_dir):
            raise InvalidRepositoryIdError("Invalid repository workspace path.")
        return workspace_dir

    def index_repository(self, repository_id: str) -> IndexingSummaryResponse:
        """Index an already-ingested and AST-analyzed repository into MongoDB Atlas."""
        inventory = self._inventory_service.get_repository_inventory(repository_id)
        ast_report = self._ast_service.get_repository_analysis(inventory.repository.id)

        workspace_dir = self._get_workspace_dir(inventory.repository.id)
        source_dir = workspace_dir / self.SOURCE_DIRNAME
        status_path = workspace_dir / self.INDEX_STATUS_FILENAME

        # Validate external service configurations upfront before generating embeddings.
        self._embedding_service.validate_configuration()
        self._vector_store.validate_configuration()

        chunks = self._chunking_service.chunk_repository(
            repository_id=inventory.repository.id,
            repository_name=inventory.repository.name,
            source_dir=source_dir,
            ast_report=ast_report,
        )

        self._vector_store.ensure_indexes()
        existing_hashes = self._vector_store.get_existing_chunk_hashes(inventory.repository.id)

        model_name = self._settings.GEMINI_EMBEDDING_MODEL
        dims = self._settings.EMBEDDING_DIMENSIONS

        chunks_to_embed: list[CodeChunk] = []
        skipped_unchanged = 0
        for chunk in chunks:
            prev = existing_hashes.get(chunk.chunk_id)
            if prev is not None and prev == (chunk.content_hash, model_name):
                skipped_unchanged += 1
            else:
                chunks_to_embed.append(chunk)

        embedded_count = 0
        stored_count = 0
        failed_count = 0
        errors: list[str] = []

        batch_size = self._settings.EMBEDDING_BATCH_SIZE
        for idx in range(0, len(chunks_to_embed), batch_size):
            batch = chunks_to_embed[idx : idx + batch_size]
            try:
                vectors = self._embedding_service.embed_chunks(batch)
                stored = self._vector_store.upsert_chunks(
                    batch, vectors, embedding_model=model_name
                )
                embedded_count += len(batch)
                stored_count += stored
            except (
                EmbeddingConfigurationError,
                EmbeddingRateLimitError,
                EmbeddingDimensionMismatchError,
            ):
                raise
            except EmbeddingAPIError as batch_exc:
                # Isolate individual chunk failures within the batch.
                if len(batch) == 1:
                    failed_count += 1
                    errors.append(f"{batch[0].chunk_id}: {batch_exc.message}")
                    continue

                for single_chunk in batch:
                    try:
                        single_vec = self._embedding_service.embed_chunks([single_chunk])
                        stored = self._vector_store.upsert_chunks(
                            [single_chunk], single_vec, embedding_model=model_name
                        )
                        embedded_count += 1
                        stored_count += stored
                    except (
                        EmbeddingConfigurationError,
                        EmbeddingRateLimitError,
                        EmbeddingDimensionMismatchError,
                    ):
                        raise
                    except EmbeddingAPIError as item_exc:
                        failed_count += 1
                        errors.append(f"{single_chunk.chunk_id}: {item_exc.message}")

        if failed_count == 0:
            active_ids = {c.chunk_id for c in chunks}
            self._vector_store.delete_stale_chunks(inventory.repository.id, active_ids)

        final_status: Literal["completed", "completed_with_errors", "failed"]
        if failed_count == 0:
            final_status = "completed"
        elif stored_count > 0 or skipped_unchanged > 0:
            final_status = "completed_with_errors"
        else:
            final_status = "failed"

        summary = IndexingSummaryResponse(
            repository_id=inventory.repository.id,
            repository_name=inventory.repository.name,
            status=final_status,
            total_python_files=len(inventory.python_files),
            total_chunks_generated=len(chunks),
            chunks_embedded=embedded_count,
            chunks_stored=stored_count,
            chunks_skipped_unchanged=skipped_unchanged,
            chunks_failed=failed_count,
            embedding_model=model_name,
            embedding_dimensions=dims,
            indexed_at=datetime.now(timezone.utc),
            errors=errors,
        )

        status_path.write_text(summary.model_dump_json(indent=2), encoding="utf-8")
        logger.info(
            "Indexed %s (chunks=%d, embedded=%d, skipped=%d, failed=%d)",
            inventory.repository.id,
            len(chunks),
            embedded_count,
            skipped_unchanged,
            failed_count,
        )
        return summary

    def get_index_status(self, repository_id: str) -> IndexingSummaryResponse:
        """Retrieve the persisted semantic indexing status for a repository."""
        inventory = self._inventory_service.get_repository_inventory(repository_id)
        workspace_dir = self._get_workspace_dir(inventory.repository.id)
        status_path = workspace_dir / self.INDEX_STATUS_FILENAME

        if not status_path.is_file():
            raise IndexStatusNotFoundError(
                f"Semantic indexing has not been performed for repository '{inventory.repository.id}'."
            )

        try:
            raw = status_path.read_text(encoding="utf-8")
            return IndexingSummaryResponse.model_validate_json(raw)
        except (OSError, json.JSONDecodeError, ValidationError) as exc:
            raise IndexStatusNotFoundError(
                "Stored semantic index status is unreadable or missing."
            ) from exc

    def list_indexed_chunks(
        self, repository_id: str, *, page: int = 1, page_size: int = 20
    ) -> IndexedChunksPageResponse:
        """Return paginated indexed chunk metadata from MongoDB for repository_id."""
        inventory = self._inventory_service.get_repository_inventory(repository_id)
        total, items = self._vector_store.list_indexed_chunks(
            inventory.repository.id, page=page, page_size=page_size
        )
        total_pages = (total + page_size - 1) // page_size if total > 0 else 0
        return IndexedChunksPageResponse(
            repository_id=inventory.repository.id,
            page=page,
            page_size=page_size,
            total_chunks=total,
            total_pages=total_pages,
            items=items,
        )

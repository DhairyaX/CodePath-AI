"""MongoDB Atlas vector storage and Atlas Vector Search service."""

from datetime import datetime, timezone
from typing import Any

from pymongo import MongoClient, UpdateOne
from pymongo.errors import ConfigurationError, OperationFailure, PyMongoError

from app.core.config import Settings
from app.core.exceptions import (
    DatabaseConfigurationError,
    DatabaseConnectionError,
    EmbeddingDimensionMismatchError,
    VectorIndexNotFoundError,
)
from app.core.logging import get_logger
from app.schemas.semantic import CodeChunk, IndexedChunkMetadata, SemanticSearchResultItem

logger = get_logger(__name__)


def build_atlas_vector_index_definition(dimensions: int) -> dict[str, Any]:
    """Return the MongoDB Atlas Vector Search index JSON definition."""
    return {
        "fields": [
            {
                "type": "vector",
                "path": "embedding",
                "numDimensions": dimensions,
                "similarity": "cosine",
            },
            {
                "type": "filter",
                "path": "repository_id",
            },
            {
                "type": "filter",
                "path": "chunk_type",
            },
            {
                "type": "filter",
                "path": "file_path",
            },
        ]
    }


class MongoVectorStoreService:
    """Manages persistent embedding storage and Atlas Vector Search queries in MongoDB."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: MongoClient | None = None,
        collection: Any | None = None,
    ) -> None:
        self._settings = settings
        self._client = client
        self._collection = collection

    def validate_configuration(self) -> None:
        """Ensure MongoDB connection settings are configured."""
        if self._collection is not None or self._client is not None:
            return
        if self._settings.MONGODB_URI is None or not self._settings.MONGODB_URI.get_secret_value().strip():
            raise DatabaseConfigurationError(
                "MONGODB_URI is not configured. Set MONGODB_URI in backend/.env to connect to MongoDB Atlas."
            )

    def _get_collection(self) -> Any:
        if self._collection is not None:
            return self._collection

        self.validate_configuration()
        if self._client is None:
            uri = self._settings.MONGODB_URI.get_secret_value().strip()  # type: ignore[union-attr]
            try:
                self._client = MongoClient(
                    uri,
                    serverSelectionTimeoutMS=int(self._settings.REQUEST_TIMEOUT * 1000),
                    connectTimeoutMS=int(self._settings.REQUEST_TIMEOUT * 1000),
                )
            except ConfigurationError as exc:
                raise DatabaseConfigurationError(
                    "Invalid MongoDB connection URI configuration."
                ) from exc

        db = self._client[self._settings.MONGODB_DATABASE]
        self._collection = db[self._settings.MONGODB_COLLECTION]
        return self._collection

    def ensure_indexes(self) -> None:
        """Create standard B-tree indexes for chunk_id uniqueness and repository queries."""
        collection = self._get_collection()
        try:
            collection.create_index("chunk_id", unique=True, name="idx_chunk_id_unique")
            collection.create_index(
                [("repository_id", 1), ("file_path", 1)],
                name="idx_repo_file_path",
            )
            collection.create_index(
                [("repository_id", 1), ("content_hash", 1)],
                name="idx_repo_content_hash",
            )
        except PyMongoError as exc:
            logger.error("Failed ensuring MongoDB indexes: %s", type(exc).__name__)
            raise DatabaseConnectionError(
                "Unable to connect to MongoDB Atlas or create collection indexes."
            ) from exc

    def get_existing_chunk_hashes(self, repository_id: str) -> dict[str, tuple[str, str]]:
        """Return {chunk_id: (content_hash, embedding_model)} for existing chunks in a repository."""
        collection = self._get_collection()
        try:
            cursor = collection.find(
                {"repository_id": repository_id},
                {"_id": 0, "chunk_id": 1, "content_hash": 1, "embedding_model": 1},
            )
            return {
                doc["chunk_id"]: (doc.get("content_hash", ""), doc.get("embedding_model", ""))
                for doc in cursor
                if "chunk_id" in doc
            }
        except PyMongoError as exc:
            raise DatabaseConnectionError(
                "Failed querying existing chunk hashes from MongoDB Atlas."
            ) from exc

    def upsert_chunks(
        self,
        chunks: list[CodeChunk],
        embeddings: list[list[float]],
        *,
        embedding_model: str,
    ) -> int:
        """Idempotently upsert chunk documents and embeddings into MongoDB."""
        if not chunks:
            return 0
        if len(chunks) != len(embeddings):
            raise ValueError("chunks and embeddings must have identical lengths.")

        expected_dims = self._settings.EMBEDDING_DIMENSIONS
        for vec in embeddings:
            if len(vec) != expected_dims:
                raise EmbeddingDimensionMismatchError(
                    f"Cannot store vector of dimension {len(vec)}; expected {expected_dims}."
                )

        collection = self._get_collection()
        now = datetime.now(timezone.utc)
        operations: list[UpdateOne] = []

        for chunk, vec in zip(chunks, embeddings):
            doc_fields = {
                "chunk_id": chunk.chunk_id,
                "repository_id": chunk.repository_id,
                "repo_id": chunk.repository_id,
                "repository_name": chunk.repository_name,
                "file_path": chunk.file_path,
                "chunk_type": chunk.chunk_type,
                "node_type": chunk.chunk_type,
                "symbol_name": chunk.symbol_name,
                "qualified_name": chunk.qualified_name,
                "start_line": chunk.start_line,
                "end_line": chunk.end_line,
                "code": chunk.code,
                "docstring": chunk.docstring,
                "imports": chunk.imports,
                "content_hash": chunk.content_hash,
                "embedding": vec,
                "embedding_model": embedding_model,
                "embedding_dimensions": len(vec),
                "metadata": chunk.metadata,
                "updated_at": now,
            }
            operations.append(
                UpdateOne(
                    {"chunk_id": chunk.chunk_id},
                    {"$set": doc_fields, "$setOnInsert": {"created_at": now}},
                    upsert=True,
                )
            )

        try:
            collection.bulk_write(operations, ordered=False)
            return len(operations)
        except PyMongoError as exc:
            logger.error("Failed upserting embedding chunks to MongoDB: %s", type(exc).__name__)
            raise DatabaseConnectionError(
                "Failed storing embedding documents in MongoDB Atlas."
            ) from exc

    def delete_stale_chunks(self, repository_id: str, active_chunk_ids: set[str]) -> int:
        """Remove previously indexed chunks for repository_id that are no longer present."""
        collection = self._get_collection()
        try:
            result = collection.delete_many(
                {
                    "repository_id": repository_id,
                    "chunk_id": {"$nin": list(active_chunk_ids)},
                }
            )
            return int(getattr(result, "deleted_count", 0))
        except PyMongoError as exc:
            raise DatabaseConnectionError(
                "Failed cleaning up stale chunks in MongoDB Atlas."
            ) from exc

    def count_repository_chunks(self, repository_id: str) -> int:
        """Return total number of stored chunks for a repository."""
        collection = self._get_collection()
        try:
            return int(collection.count_documents({"repository_id": repository_id}))
        except PyMongoError as exc:
            raise DatabaseConnectionError(
                "Failed counting repository chunks in MongoDB Atlas."
            ) from exc

    def list_indexed_chunks(
        self, repository_id: str, *, page: int = 1, page_size: int = 20
    ) -> tuple[int, list[IndexedChunkMetadata]]:
        """Fetch paginated chunk metadata for repository_id without embedding arrays."""
        collection = self._get_collection()
        skip = (page - 1) * page_size
        projection = {
            "_id": 0,
            "chunk_id": 1,
            "repository_id": 1,
            "repository_name": 1,
            "file_path": 1,
            "chunk_type": 1,
            "symbol_name": 1,
            "qualified_name": 1,
            "start_line": 1,
            "end_line": 1,
            "docstring": 1,
            "content_hash": 1,
            "embedding_model": 1,
            "updated_at": 1,
        }
        try:
            total = int(collection.count_documents({"repository_id": repository_id}))
            cursor = (
                collection.find({"repository_id": repository_id}, projection)
                .sort([("file_path", 1), ("start_line", 1)])
                .skip(skip)
                .limit(page_size)
            )
            items = [IndexedChunkMetadata.model_validate(doc) for doc in cursor]
            return total, items
        except PyMongoError as exc:
            raise DatabaseConnectionError(
                "Failed listing indexed chunks from MongoDB Atlas."
            ) from exc

    def _verify_vector_index_ready(self, collection: Any) -> str:
        """Verify Atlas Vector Search index readiness, dimensions, and return repo filter field."""
        list_fn = getattr(collection, "list_search_indexes", None)
        if list_fn is None:
            return "repository_id"

        index_name = self._settings.MONGODB_VECTOR_INDEX
        try:
            indexes = list(list_fn(name=index_name))
        except OperationFailure as exc:
            msg = str(exc).lower()
            if "not supported" in msg or "atlas" in msg or "command" in msg:
                raise VectorIndexNotFoundError(
                    f"MongoDB Atlas Vector Search index '{index_name}' is unavailable on this MongoDB deployment."
                ) from exc
            raise DatabaseConnectionError(
                "Failed verifying MongoDB Atlas Vector Search index."
            ) from exc
        except PyMongoError as exc:
            raise DatabaseConnectionError(
                "Failed inspecting MongoDB Atlas Vector Search indexes."
            ) from exc

        if not indexes:
            raise VectorIndexNotFoundError(
                f"Atlas Vector Search index '{index_name}' was not found on collection "
                f"'{self._settings.MONGODB_COLLECTION}'. Create it in MongoDB Atlas before searching."
            )

        idx_info = indexes[0]
        if idx_info.get("queryable") is False or idx_info.get("status") in {"FAILED", "DOES_NOT_EXIST"}:
            raise VectorIndexNotFoundError(
                f"Atlas Vector Search index '{index_name}' is not ready (status={idx_info.get('status')})."
            )

        # Check configured dimensions and filter field names when exposed in latestDefinition
        definition = idx_info.get("latestDefinition") or {}
        filter_paths: set[str] = set()
        for field in definition.get("fields", []):
            if field.get("type") == "vector" and field.get("path") == "embedding":
                idx_dims = field.get("numDimensions")
                if isinstance(idx_dims, int) and idx_dims != self._settings.EMBEDDING_DIMENSIONS:
                    raise EmbeddingDimensionMismatchError(
                        f"Atlas Vector Search index '{index_name}' expects {idx_dims} dimensions, "
                        f"but EMBEDDING_DIMENSIONS is configured as {self._settings.EMBEDDING_DIMENSIONS}."
                    )
            elif field.get("type") == "filter" and isinstance(field.get("path"), str):
                filter_paths.add(field["path"])

        if "repository_id" in filter_paths:
            return "repository_id"
        if "repo_id" in filter_paths:
            return "repo_id"
        if filter_paths:
            raise VectorIndexNotFoundError(
                f"Atlas Vector Search index '{index_name}' is missing a filter field for 'repository_id' or 'repo_id'."
            )
        return "repository_id"

    def vector_search(
        self,
        *,
        repository_id: str,
        query_vector: list[float],
        top_k: int,
    ) -> list[SemanticSearchResultItem]:
        """Run MongoDB Atlas $vectorSearch filtered strictly to repository_id."""
        expected_dims = self._settings.EMBEDDING_DIMENSIONS
        if len(query_vector) != expected_dims:
            raise EmbeddingDimensionMismatchError(
                f"Query embedding dimension mismatch: expected {expected_dims}, got {len(query_vector)}."
            )

        collection = self._get_collection()
        repo_filter_field = self._verify_vector_index_ready(collection)

        index_name = self._settings.MONGODB_VECTOR_INDEX
        pipeline = [
            {
                "$vectorSearch": {
                    "index": index_name,
                    "path": "embedding",
                    "queryVector": query_vector,
                    "numCandidates": max(top_k * 10, 50),
                    "limit": top_k,
                    "filter": {repo_filter_field: {"$eq": repository_id}},
                }
            },
            {
                "$project": {
                    "_id": 0,
                    "chunk_id": 1,
                    "repository_id": 1,
                    "file_path": 1,
                    "chunk_type": 1,
                    "symbol_name": 1,
                    "qualified_name": 1,
                    "start_line": 1,
                    "end_line": 1,
                    "code": 1,
                    "docstring": 1,
                    "similarity_score": {"$meta": "vectorSearchScore"},
                }
            },
        ]

        try:
            raw_results = list(collection.aggregate(pipeline))
        except OperationFailure as exc:
            msg = str(exc).lower()
            if "$vectorsearch" in msg or "index" in msg or "atlas" in msg:
                raise VectorIndexNotFoundError(
                    f"MongoDB Atlas Vector Search failed for index '{index_name}'. "
                    "Ensure the vector index exists and includes 'repository_id' as a filter field."
                ) from exc
            raise DatabaseConnectionError(
                "MongoDB Atlas vector search query failed."
            ) from exc
        except PyMongoError as exc:
            raise DatabaseConnectionError(
                "Failed executing vector search against MongoDB Atlas."
            ) from exc

        results: list[SemanticSearchResultItem] = []
        for doc in raw_results:
            results.append(
                SemanticSearchResultItem(
                    chunk_id=doc["chunk_id"],
                    repository_id=doc["repository_id"],
                    file_path=doc["file_path"],
                    chunk_type=doc["chunk_type"],
                    symbol_name=doc["symbol_name"],
                    qualified_name=doc["qualified_name"],
                    start_line=doc["start_line"],
                    end_line=doc["end_line"],
                    code=doc["code"],
                    docstring=doc.get("docstring"),
                    similarity_score=float(doc.get("similarity_score", 0.0)),
                )
            )
        return results

"""Unit tests for GeminiEmbeddingService and MongoVectorStoreService using mocks."""

from types import SimpleNamespace

import pytest
from pymongo.errors import OperationFailure, PyMongoError

from app.core.config import Settings
from app.core.exceptions import (
    DatabaseConfigurationError,
    DatabaseConnectionError,
    EmbeddingConfigurationError,
    EmbeddingDimensionMismatchError,
    EmbeddingRateLimitError,
    VectorIndexNotFoundError,
)
from app.schemas.semantic import CodeChunk
from app.services.embedding_service import GeminiEmbeddingService
from app.services.vector_store_service import (
    MongoVectorStoreService,
    build_atlas_vector_index_definition,
)


class FakeEmbeddingClient:
    """Mock google.genai.Client recording embed_content calls."""

    def __init__(self, *, dims: int = 8, fail_times: int = 0, always_rate_limit: bool = False) -> None:
        self.dims = dims
        self.fail_times = fail_times
        self.always_rate_limit = always_rate_limit
        self.calls: list[dict] = []
        self.models = self

    def embed_content(self, *, model: str, contents: list[str], config) -> SimpleNamespace:
        self.calls.append({"model": model, "contents": list(contents), "config": config})
        if self.always_rate_limit:
            raise RuntimeError("429 RESOURCE_EXHAUSTED: rate limit exceeded")
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("503 temporarily unavailable")

        embeddings = [
            SimpleNamespace(values=[float(idx + 1) / (self.dims + 1)] * self.dims)
            for idx, _ in enumerate(contents)
        ]
        return SimpleNamespace(embeddings=embeddings)


class FakeMongoCollection:
    """In-memory test double mimicking PyMongo Collection & Atlas Vector Search."""

    def __init__(self, *, has_vector_index: bool = True, index_dims: int = 8) -> None:
        self.docs: dict[str, dict] = {}
        self.indexes: list[str] = []
        self.has_vector_index = has_vector_index
        self.index_dims = index_dims
        self.last_pipeline: list[dict] | None = None

    def create_index(self, keys, **kwargs) -> str:
        name = kwargs.get("name", str(keys))
        if name not in self.indexes:
            self.indexes.append(name)
        return name

    def find(self, filt: dict, projection: dict | None = None):
        repo_id = filt.get("repository_id")
        matched = [
            dict(doc)
            for doc in self.docs.values()
            if repo_id is None or doc.get("repository_id") == repo_id
        ]
        return _FakeCursor(matched)

    def bulk_write(self, operations: list, ordered: bool = False) -> None:
        for op in operations:
            cid = op._filter["chunk_id"]
            update = op._doc
            existing = self.docs.get(cid, {})
            new_doc = dict(existing)
            new_doc.update(update.get("$set", {}))
            if cid not in self.docs:
                new_doc.update(update.get("$setOnInsert", {}))
            self.docs[cid] = new_doc

    def delete_many(self, filt: dict):
        repo_id = filt.get("repository_id")
        excluded = set(filt.get("chunk_id", {}).get("$nin", []))
        to_delete = [
            cid
            for cid, doc in self.docs.items()
            if doc.get("repository_id") == repo_id and cid not in excluded
        ]
        for cid in to_delete:
            del self.docs[cid]
        return SimpleNamespace(deleted_count=len(to_delete))

    def count_documents(self, filt: dict, **kwargs) -> int:
        repo_id = filt.get("repository_id")
        return sum(1 for d in self.docs.values() if repo_id is None or d.get("repository_id") == repo_id)

    def list_search_indexes(self, name: str | None = None):
        if not self.has_vector_index:
            return []
        return [
            {
                "name": name or "code_chunks_vector_index",
                "queryable": True,
                "status": "READY",
                "latestDefinition": {
                    "fields": [
                        {"type": "vector", "path": "embedding", "numDimensions": self.index_dims},
                        {"type": "filter", "path": "repository_id"},
                    ]
                },
            }
        ]

    def aggregate(self, pipeline: list[dict]):
        self.last_pipeline = pipeline
        vs = pipeline[0]["$vectorSearch"]
        flt = vs.get("filter", {})
        repo_filter = (
            flt.get("repository_id", {}).get("$eq")
            if "repository_id" in flt
            else flt.get("repo_id", {}).get("$eq")
        )
        limit = vs["limit"]
        qvec = vs["queryVector"]

        scored = []
        for doc in self.docs.values():
            if repo_filter is not None and doc.get("repository_id") != repo_filter:
                continue
            emb = doc["embedding"]
            # Cosine similarity approximation for deterministic ordering
            dot = sum(a * b for a, b in zip(qvec, emb))
            norm_a = sum(a * a for a in qvec) ** 0.5 or 1.0
            norm_b = sum(b * b for b in emb) ** 0.5 or 1.0
            score = dot / (norm_a * norm_b)
            scored.append({**doc, "similarity_score": score})

        scored.sort(key=lambda d: -d["similarity_score"])
        return scored[:limit]


class _FakeCursor:
    def __init__(self, items: list[dict]) -> None:
        self._items = items

    def sort(self, keys):
        self._items.sort(key=lambda d: (d.get("file_path", ""), d.get("start_line", 0)))
        return self

    def skip(self, n: int):
        self._items = self._items[n:]
        return self

    def limit(self, n: int):
        self._items = self._items[:n]
        return self

    def __iter__(self):
        return iter(self._items)


def _sample_chunk(chunk_id: str = "c1", repo_id: str = "repo-a") -> CodeChunk:
    return CodeChunk(
        chunk_id=chunk_id,
        repository_id=repo_id,
        repository_name="demo",
        file_path="src/auth.py",
        chunk_type="function",
        symbol_name="authenticate",
        qualified_name="src.auth.authenticate",
        start_line=1,
        end_line=3,
        code="def authenticate(user):\n    return True",
        docstring="Authenticate user.",
        imports=[],
        content_hash=f"hash-{chunk_id}",
    )


def test_embedding_service_deduplicates_batches_retries_and_uses_task_types(tmp_path) -> None:
    settings = Settings(
        REPOSITORY_STORAGE_PATH=str(tmp_path),
        GEMINI_API_KEY="test-key",
        GEMINI_EMBEDDING_MODEL="gemini-embedding-001",
        EMBEDDING_DIMENSIONS=8,
        EMBEDDING_BATCH_SIZE=2,
        EMBEDDING_MAX_RETRIES=1,
    )
    fake_client = FakeEmbeddingClient(dims=8, fail_times=1)
    service = GeminiEmbeddingService(settings=settings, client=fake_client)

    vectors = service.embed_texts(["alpha", "beta", "alpha", "gamma"], task_type="RETRIEVAL_DOCUMENT")
    assert len(vectors) == 4
    assert all(len(v) == 8 for v in vectors)
    assert vectors[0] == vectors[2]  # Deduplicated text shares vector
    # Call 1 failed & retried for ["alpha", "beta"], call 3 was ["gamma"]
    assert fake_client.calls[0]["model"] == "gemini-embedding-001"
    assert fake_client.calls[0]["config"].task_type == "RETRIEVAL_DOCUMENT"
    assert fake_client.calls[0]["config"].output_dimensionality == 8

    qvec = service.embed_query("how does auth work?")
    assert len(qvec) == 8
    assert fake_client.calls[-1]["config"].task_type == "RETRIEVAL_QUERY"


def test_embedding_validation_errors(tmp_path) -> None:
    no_key = Settings(REPOSITORY_STORAGE_PATH=str(tmp_path), GEMINI_API_KEY=None)
    with pytest.raises(EmbeddingConfigurationError):
        GeminiEmbeddingService(settings=no_key).validate_configuration()

    bad_dims = Settings.model_construct(
        REPOSITORY_STORAGE_PATH=str(tmp_path),
        GEMINI_API_KEY="secret-key",
        GEMINI_EMBEDDING_MODEL="gemini-embedding-001",
        EMBEDDING_DIMENSIONS=4096,
    )
    with pytest.raises(EmbeddingConfigurationError):
        GeminiEmbeddingService(settings=bad_dims, client=FakeEmbeddingClient()).validate_configuration()

    mismatch_settings = Settings(
        REPOSITORY_STORAGE_PATH=str(tmp_path),
        GEMINI_API_KEY="secret-key",
        EMBEDDING_DIMENSIONS=8,
    )
    wrong_dim_client = FakeEmbeddingClient(dims=4)
    with pytest.raises(EmbeddingDimensionMismatchError):
        GeminiEmbeddingService(settings=mismatch_settings, client=wrong_dim_client).embed_query("hi")

    rate_settings = Settings(
        REPOSITORY_STORAGE_PATH=str(tmp_path),
        GEMINI_API_KEY="secret-key",
        EMBEDDING_DIMENSIONS=8,
        EMBEDDING_MAX_RETRIES=0,
    )
    with pytest.raises(EmbeddingRateLimitError):
        GeminiEmbeddingService(
            settings=rate_settings, client=FakeEmbeddingClient(always_rate_limit=True)
        ).embed_query("hi")


def test_vector_store_upsert_idempotency_filtering_and_missing_index(tmp_path) -> None:
    settings = Settings(
        REPOSITORY_STORAGE_PATH=str(tmp_path),
        MONGODB_URI="mongodb+srv://user:pass@cluster.example.com/",
        EMBEDDING_DIMENSIONS=8,
    )
    fake_col = FakeMongoCollection(has_vector_index=True, index_dims=8)
    store = MongoVectorStoreService(settings=settings, collection=fake_col)

    store.ensure_indexes()
    assert "idx_chunk_id_unique" in fake_col.indexes

    c_a = _sample_chunk("c-a", "repo-a")
    c_b = _sample_chunk("c-b", "repo-b")
    vec_a = [1.0] + [0.0] * 7
    vec_b = [0.0, 1.0] + [0.0] * 6

    store.upsert_chunks([c_a, c_b], [vec_a, vec_b], embedding_model="gemini-embedding-001")
    # Repeat upsert must remain idempotent (2 docs total, no duplicates)
    store.upsert_chunks([c_a], [vec_a], embedding_model="gemini-embedding-001")
    assert len(fake_col.docs) == 2

    # Ensure secrets are never stored in MongoDB documents
    stored_doc = fake_col.docs["c-a"]
    assert "mongodb+srv" not in str(stored_doc)
    assert "GEMINI_API_KEY" not in stored_doc

    # Search scoped strictly to repo-a
    results = store.vector_search(repository_id="repo-a", query_vector=vec_a, top_k=5)
    assert len(results) == 1
    assert results[0].repository_id == "repo-a"
    assert results[0].chunk_id == "c-a"
    assert fake_col.last_pipeline is not None
    assert fake_col.last_pipeline[0]["$vectorSearch"]["filter"] == {
        "repository_id": {"$eq": "repo-a"}
    }

    # Missing Atlas Vector Search index raises VectorIndexNotFoundError
    fake_col.has_vector_index = False
    with pytest.raises(VectorIndexNotFoundError):
        store.vector_search(repository_id="repo-a", query_vector=vec_a, top_k=5)

    # Index dimension mismatch raises EmbeddingDimensionMismatchError
    fake_col.has_vector_index = True
    fake_col.index_dims = 768
    with pytest.raises(EmbeddingDimensionMismatchError):
        store.vector_search(repository_id="repo-a", query_vector=vec_a, top_k=5)


def test_vector_store_config_and_connection_errors(tmp_path) -> None:
    no_uri = Settings(REPOSITORY_STORAGE_PATH=str(tmp_path), MONGODB_URI=None)
    with pytest.raises(DatabaseConfigurationError):
        MongoVectorStoreService(settings=no_uri).validate_configuration()

    class BrokenCollection:
        def count_documents(self, _filt):
            raise PyMongoError("connection refused")

        def aggregate(self, _pipeline):
            raise OperationFailure("unknown $vectorSearch")

    settings = Settings(
        REPOSITORY_STORAGE_PATH=str(tmp_path),
        MONGODB_URI="mongodb+srv://u:p@cluster/",
        EMBEDDING_DIMENSIONS=8,
    )
    broken_store = MongoVectorStoreService(settings=settings, collection=BrokenCollection())
    with pytest.raises(DatabaseConnectionError):
        broken_store.count_repository_chunks("repo-1")
    with pytest.raises(VectorIndexNotFoundError):
        broken_store.vector_search(repository_id="repo-1", query_vector=[0.1] * 8, top_k=3)


def test_atlas_vector_index_definition_helper() -> None:
    defn = build_atlas_vector_index_definition(768)
    assert defn["fields"][0]["numDimensions"] == 768
    assert defn["fields"][0]["path"] == "embedding"
    filter_paths = {f["path"] for f in defn["fields"] if f["type"] == "filter"}
    assert "repository_id" in filter_paths


def test_vector_store_adapts_to_repo_id_filter_field(tmp_path) -> None:
    class RepoIdIndexCollection(FakeMongoCollection):
        def list_search_indexes(self, name: str | None = None):
            return [
                {
                    "name": name or "vector_index",
                    "queryable": True,
                    "status": "READY",
                    "latestDefinition": {
                        "fields": [
                            {"type": "vector", "path": "embedding", "numDimensions": 8},
                            {"type": "filter", "path": "repo_id"},
                            {"type": "filter", "path": "node_type"},
                        ]
                    },
                }
            ]

    settings = Settings(
        REPOSITORY_STORAGE_PATH=str(tmp_path),
        MONGODB_URI="mongodb+srv://user:pass@cluster.example.com/",
        MONGODB_VECTOR_INDEX="vector_index",
        EMBEDDING_DIMENSIONS=8,
    )
    col = RepoIdIndexCollection(has_vector_index=True, index_dims=8)
    store = MongoVectorStoreService(settings=settings, collection=col)

    chunk = _sample_chunk("c-repo-id", "repo-xyz")
    vec = [1.0] + [0.0] * 7
    store.upsert_chunks([chunk], [vec], embedding_model="gemini-embedding-001")
    results = store.vector_search(repository_id="repo-xyz", query_vector=vec, top_k=3)

    assert len(results) == 1
    assert col.last_pipeline is not None
    assert col.last_pipeline[0]["$vectorSearch"]["filter"] == {
        "repo_id": {"$eq": "repo-xyz"}
    }

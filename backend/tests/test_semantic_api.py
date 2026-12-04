"""Integration and API tests for Phase 4 semantic indexing and vector search endpoints."""

from fastapi.testclient import TestClient
import httpx
import pytest

from app.api.routes.analysis import get_ast_analysis_service
from app.api.routes.repository import get_inventory_service
from app.api.routes.semantic import get_indexing_service, get_search_service
from app.core.config import Settings, get_settings
from app.main import create_app
from app.services.ast_service import ASTAnalysisService
from app.services.chunking_service import CodeChunkingService
from app.services.embedding_service import GeminiEmbeddingService
from app.services.github_service import GitHubService
from app.services.indexing_service import SemanticIndexingService
from app.services.inventory_service import RepositoryInventoryService
from app.services.search_service import SemanticSearchService
from app.services.vector_store_service import MongoVectorStoreService
from tests.conftest import build_zip_bytes
from tests.test_embedding_and_vector_store import FakeEmbeddingClient, FakeMongoCollection


class KeywordDeterministicEmbeddingClient:
    """Fake Gemini client returning orthogonal unit-like vectors by keyword for search ranking tests."""

    def __init__(self, dims: int = 8) -> None:
        self.dims = dims
        self.models = self
        self.call_count = 0

    def embed_content(self, *, model: str, contents: list[str], config):
        from types import SimpleNamespace

        self.call_count += 1
        vectors = []
        for text in contents:
            low = text.lower()
            if "authentic" in low or "login" in low or "password" in low:
                vec = [0.95, 0.05] + [0.0] * (self.dims - 2)
            elif "database" in low or "query" in low:
                vec = [0.05, 0.95] + [0.0] * (self.dims - 2)
            else:
                vec = [0.1, 0.1, 0.9] + [0.0] * (self.dims - 3)
            vectors.append(SimpleNamespace(values=vec))
        return SimpleNamespace(embeddings=vectors)


@pytest.fixture
def semantic_api_client(tmp_path):
    """Create a TestClient wired with Phase 1, 2, and mocked Phase 4 services."""
    storage_dir = tmp_path / "repositories"
    storage_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        REPOSITORY_STORAGE_PATH=str(storage_dir),
        GEMINI_API_KEY="fake-gemini-key",
        GEMINI_EMBEDDING_MODEL="gemini-embedding-001",
        EMBEDDING_DIMENSIONS=8,
        EMBEDDING_BATCH_SIZE=2,
        MONGODB_URI="mongodb+srv://user:pass@cluster.example.com/",
        DEFAULT_SEARCH_TOP_K=5,
    )

    sample_zip = build_zip_bytes(
        {
            "auth-demo-1/": b"",
            "auth-demo-1/src/auth.py": '''
def authenticate_user(username: str, password: str) -> bool:
    """Authenticates a user against stored credentials."""
    return bool(username and password)
''',
            "auth-demo-1/src/db.py": '''
def query_records(table: str) -> list:
    """Query records from the database."""
    return []
''',
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/demo/auth":
            return httpx.Response(200, json={"default_branch": "main", "private": False, "size": 20})
        if request.url.path == "/repos/demo/auth/zipball/main":
            return httpx.Response(200, content=sample_zip)
        return httpx.Response(404)

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    inventory_service = RepositoryInventoryService(
        settings=settings,
        github_service=GitHubService(settings=settings, http_client=mock_http),
    )
    ast_service = ASTAnalysisService(settings=settings, inventory_service=inventory_service)
    fake_genai = KeywordDeterministicEmbeddingClient(dims=8)
    fake_col = FakeMongoCollection(has_vector_index=True, index_dims=8)
    embedding_service = GeminiEmbeddingService(settings=settings, client=fake_genai)
    vector_store = MongoVectorStoreService(settings=settings, collection=fake_col)

    indexing_service = SemanticIndexingService(
        settings=settings,
        inventory_service=inventory_service,
        ast_service=ast_service,
        chunking_service=CodeChunkingService(settings=settings),
        embedding_service=embedding_service,
        vector_store=vector_store,
    )
    search_service = SemanticSearchService(
        settings=settings,
        inventory_service=inventory_service,
        embedding_service=embedding_service,
        vector_store=vector_store,
    )

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_inventory_service] = lambda: inventory_service
    app.dependency_overrides[get_ast_analysis_service] = lambda: ast_service
    app.dependency_overrides[get_indexing_service] = lambda: indexing_service
    app.dependency_overrides[get_search_service] = lambda: search_service

    with TestClient(app) as client:
        yield client, fake_col, fake_genai


def test_semantic_indexing_idempotency_status_chunks_and_search(semantic_api_client) -> None:
    client, fake_col, fake_genai = semantic_api_client

    # Ingest repo (Phase 1)
    ingest_res = client.post(
        "/api/repository/analyze",
        json={"repository_url": "https://github.com/demo/auth"},
    )
    assert ingest_res.status_code == 200
    repo_id = ingest_res.json()["repository"]["id"]

    # Index before AST analysis -> 404 analysis_not_found
    premature_idx = client.post(f"/api/repository/{repo_id}/index-code")
    assert premature_idx.status_code == 404
    assert premature_idx.json()["error"]["code"] == "analysis_not_found"

    # Run AST analysis (Phase 2)
    ast_res = client.post(f"/api/repository/{repo_id}/analyze-code")
    assert ast_res.status_code == 200

    # Status before indexing -> 404 index_status_not_found
    missing_status = client.get(f"/api/repository/{repo_id}/index-status")
    assert missing_status.status_code == 404
    assert missing_status.json()["error"]["code"] == "index_status_not_found"

    # Run semantic indexing (Phase 4)
    idx_res = client.post(f"/api/repository/{repo_id}/index-code")
    assert idx_res.status_code == 200
    summary = idx_res.json()
    assert summary["status"] == "completed"
    assert summary["total_chunks_generated"] == 2
    assert summary["chunks_embedded"] == 2
    assert summary["chunks_stored"] == 2
    assert summary["chunks_skipped_unchanged"] == 0
    assert summary["chunks_failed"] == 0
    assert summary["embedding_model"] == "gemini-embedding-001"
    assert summary["embedding_dimensions"] == 8

    # Re-running indexing skips unchanged chunks and avoids duplicate Gemini calls
    calls_before = fake_genai.call_count
    reidx_res = client.post(f"/api/repository/{repo_id}/index-code")
    assert reidx_res.status_code == 200
    reidx = reidx_res.json()
    assert reidx["chunks_embedded"] == 0
    assert reidx["chunks_skipped_unchanged"] == 2
    assert fake_genai.call_count == calls_before
    assert len(fake_col.docs) == 2

    # Index status endpoint
    status_res = client.get(f"/api/repository/{repo_id}/index-status")
    assert status_res.status_code == 200
    assert status_res.json()["chunks_skipped_unchanged"] == 2

    # Paginated indexed-chunks endpoint
    chunks_res = client.get(
        f"/api/repository/{repo_id}/indexed-chunks",
        params={"page": 1, "page_size": 1},
    )
    assert chunks_res.status_code == 200
    page_data = chunks_res.json()
    assert page_data["total_chunks"] == 2
    assert page_data["total_pages"] == 2
    assert len(page_data["items"]) == 1
    assert "embedding" not in page_data["items"][0]

    # Natural-language semantic search
    search_res = client.post(
        f"/api/repository/{repo_id}/search",
        json={"query": "Where is user authentication handled?", "top_k": 2},
    )
    assert search_res.status_code == 200
    search_data = search_res.json()
    assert search_data["total_results"] == 2
    assert search_data["results"][0]["symbol_name"] == "authenticate_user"
    assert search_data["results"][0]["file_path"] == "src/auth.py"
    assert search_data["results"][0]["similarity_score"] > search_data["results"][1]["similarity_score"]

    # Missing Atlas vector index surfaces actionable 503 error
    fake_col.has_vector_index = False
    no_idx_res = client.post(
        f"/api/repository/{repo_id}/search",
        json={"query": "Where is user authentication handled?"},
    )
    assert no_idx_res.status_code == 503
    assert no_idx_res.json()["error"]["code"] == "vector_index_not_found"


def test_partial_chunk_failure_continues_indexing(tmp_path) -> None:
    storage_dir = tmp_path / "repositories"
    storage_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        REPOSITORY_STORAGE_PATH=str(storage_dir),
        GEMINI_API_KEY="fake-key",
        EMBEDDING_DIMENSIONS=8,
        EMBEDDING_BATCH_SIZE=2,
        EMBEDDING_MAX_RETRIES=0,
        MONGODB_URI="mongodb+srv://u:p@cluster/",
    )

    class PartialFailClient:
        def __init__(self) -> None:
            self.models = self

        def embed_content(self, *, model: str, contents: list[str], config):
            from types import SimpleNamespace

            if any("bad_chunk" in t for t in contents):
                raise RuntimeError("500 internal model failure")
            return SimpleNamespace(
                embeddings=[SimpleNamespace(values=[0.1] * 8) for _ in contents]
            )

    sample_zip = build_zip_bytes(
        {
            "partial-1/src/mod.py": "def good_chunk():\n    return 1\n\ndef bad_chunk():\n    return 2\n"
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/demo/partial":
            return httpx.Response(200, json={"default_branch": "main", "private": False, "size": 10})
        if request.url.path == "/repos/demo/partial/zipball/main":
            return httpx.Response(200, content=sample_zip)
        return httpx.Response(404)

    inventory_service = RepositoryInventoryService(
        settings=settings,
        github_service=GitHubService(
            settings=settings, http_client=httpx.Client(transport=httpx.MockTransport(handler))
        ),
    )
    ast_service = ASTAnalysisService(settings=settings, inventory_service=inventory_service)
    fake_col = FakeMongoCollection(has_vector_index=True, index_dims=8)
    indexing_service = SemanticIndexingService(
        settings=settings,
        inventory_service=inventory_service,
        ast_service=ast_service,
        chunking_service=CodeChunkingService(settings=settings),
        embedding_service=GeminiEmbeddingService(settings=settings, client=PartialFailClient()),
        vector_store=MongoVectorStoreService(settings=settings, collection=fake_col),
    )

    repo_id = inventory_service.ingest_repository("https://github.com/demo/partial").repository.id
    ast_service.analyze_repository(repo_id)
    summary = indexing_service.index_repository(repo_id)

    assert summary.status == "completed_with_errors"
    assert summary.total_chunks_generated == 2
    assert summary.chunks_embedded == 1
    assert summary.chunks_stored == 1
    assert summary.chunks_failed == 1
    assert len(summary.errors) == 1


def test_missing_repo_and_invalid_search_validation(semantic_api_client) -> None:
    client, _col, _genai = semantic_api_client

    assert client.post("/api/repository/missing-id/index-code").status_code == 404
    assert client.get("/api/repository/missing-id/index-status").status_code == 404
    assert (
        client.post(
            "/api/repository/missing-id/search",
            json={"query": "find auth"},
        ).status_code
        == 404
    )

    # Empty query and out-of-bounds top_k rejected by Pydantic validation
    assert (
        client.post(
            "/api/repository/missing-id/search",
            json={"query": "   ", "top_k": 5},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/repository/missing-id/search",
            json={"query": "valid query", "top_k": 0},
        ).status_code
        == 422
    )

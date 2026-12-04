"""Unit and API tests for Phase 5 MongoDB state persistence, RAG, path tracing, and onboarding."""

from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest

from app.api.routes.analysis import get_ast_analysis_service
from app.api.routes.graph import get_graph_service
from app.api.routes.rag import get_rag_service
from app.api.routes.repository import get_inventory_service
from app.api.routes.semantic import get_indexing_service, get_search_service
from app.core.config import Settings, get_settings
from app.main import create_app
from app.services.ast_service import ASTAnalysisService
from app.services.chunking_service import CodeChunkingService
from app.services.embedding_service import GeminiEmbeddingService
from app.services.github_service import GitHubService
from app.services.graph_service import GraphService
from app.services.indexing_service import SemanticIndexingService
from app.services.inventory_service import RepositoryInventoryService
from app.services.rag_service import RAGService, _sanitize_mermaid_label
from app.services.search_service import SemanticSearchService
from app.services.state_store_service import MongoStateStoreService
from app.services.vector_store_service import MongoVectorStoreService
from tests.conftest import build_zip_bytes
from tests.test_embedding_and_vector_store import FakeMongoCollection
from tests.test_semantic_api import KeywordDeterministicEmbeddingClient


class FakeStateCollection:
    """In-memory MongoDB collection double for repositories, ast_reports, and dependency_graphs."""

    def __init__(self) -> None:
        self.docs: dict[str, dict] = {}

    def create_index(self, keys, **kwargs):
        return kwargs.get("name", str(keys))

    def replace_one(self, filt: dict, doc: dict, upsert: bool = False):
        rid = filt["repository_id"]
        self.docs[rid] = dict(doc)
        return SimpleNamespace(matched_count=1, modified_count=1)

    def find_one(self, filt: dict, projection: dict | None = None):
        rid = filt["repository_id"]
        doc = self.docs.get(rid)
        return dict(doc) if doc else None

    def find(self, filt: dict, projection: dict | None = None):
        items = [dict(d) for d in self.docs.values()]
        return _StateCursor(items)

    def count_documents(self, filt: dict, limit: int = 0) -> int:
        rid = filt.get("repository_id")
        return sum(1 for d in self.docs.values() if rid is None or d.get("repository_id") == rid)


class _StateCursor:
    def __init__(self, items: list[dict]) -> None:
        self._items = items

    def sort(self, field: str, direction: int = 1):
        self._items.sort(key=lambda d: d.get(field, ""), reverse=(direction < 0))
        return self

    def __iter__(self):
        return iter(self._items)


class FakeStateDatabase:
    """In-memory MongoDB database mapping collection names to FakeStateCollection / FakeMongoCollection."""

    def __init__(self, chunks_collection: FakeMongoCollection) -> None:
        self._collections: dict[str, object] = {
            "repositories": FakeStateCollection(),
            "ast_reports": FakeStateCollection(),
            "dependency_graphs": FakeStateCollection(),
            "code_chunks": chunks_collection,
        }

    def __getitem__(self, name: str):
        if name not in self._collections:
            self._collections[name] = FakeStateCollection()
        return self._collections[name]


class FakeGenAIModelClient:
    """Mock google.genai.Client recording generate_content prompts and returning grounded markdown."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.models = self

    def generate_content(self, *, model: str, contents: str, config=None):
        self.calls.append({"model": model, "contents": contents, "config": config})
        if "Shortest" in contents or "Structural Call Path" in contents:
            return SimpleNamespace(
                text="## Execution Trace\n1. `src/main.py:4-6` (`login`) calls `AuthService.authenticate`.\n2. `src/auth.py:5-7` calls `verify_token`."
            )
        if "Onboarding" in str(getattr(config, "system_instruction", "")):
            return SimpleNamespace(
                text="## Overview\nDemo auth repository.\n\n## System Architecture\nModular service layer."
            )
        return SimpleNamespace(
            text="Authentication is handled by `login` (`src/main.py:4-6`) which delegates to `AuthService.authenticate` (`src/auth.py:5-7`)."
        )


@pytest.fixture
def rag_test_client(tmp_path):
    storage_dir = tmp_path / "repositories"
    storage_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        REPOSITORY_STORAGE_PATH=str(storage_dir),
        GEMINI_API_KEY="fake-key",
        GEMINI_GENERATION_MODEL="gemini-2.5-flash",
        EMBEDDING_DIMENSIONS=8,
        MONGODB_URI="mongodb+srv://u:p@cluster.example.com/",
    )

    sample_zip = build_zip_bytes(
        {
            "rag-demo-1/": b"",
            "rag-demo-1/src/__init__.py": "",
            "rag-demo-1/src/main.py": '''"""Entry module."""
from .auth import AuthService

def login(auth: AuthService) -> bool:
    """Handle login flow."""
    return auth.authenticate("token")
''',
            "rag-demo-1/src/auth.py": '''"""Auth service module."""
class AuthService:
    """Authenticates tokens."""
    def authenticate(self, token: str) -> bool:
        """Verify user token."""
        return verify_token(token)

def verify_token(token: str) -> bool:
    """Check token non-empty."""
    return bool(token)
''',
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/demo/rag-app":
            return httpx.Response(200, json={"default_branch": "main", "private": False, "size": 20})
        if request.url.path == "/repos/demo/rag-app/zipball/main":
            return httpx.Response(200, content=sample_zip)
        return httpx.Response(404)

    fake_chunks_col = FakeMongoCollection(has_vector_index=True, index_dims=8)
    fake_state_db = FakeStateDatabase(fake_chunks_col)
    state_store = MongoStateStoreService(settings=settings, db=fake_state_db)

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    inventory_service = RepositoryInventoryService(
        settings=settings,
        github_service=GitHubService(settings=settings, http_client=mock_http),
        state_store=state_store,
    )
    ast_service = ASTAnalysisService(
        settings=settings, inventory_service=inventory_service, state_store=state_store
    )
    graph_service = GraphService(
        settings=settings, ast_service=ast_service, state_store=state_store
    )
    fake_embed_client = KeywordDeterministicEmbeddingClient(dims=8)
    embedding_service = GeminiEmbeddingService(settings=settings, client=fake_embed_client)
    vector_store = MongoVectorStoreService(settings=settings, collection=fake_chunks_col)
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
    fake_gen_client = FakeGenAIModelClient()
    rag_service = RAGService(
        settings=settings,
        inventory_service=inventory_service,
        ast_service=ast_service,
        graph_service=graph_service,
        search_service=search_service,
        genai_client=fake_gen_client,
    )

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_inventory_service] = lambda: inventory_service
    app.dependency_overrides[get_ast_analysis_service] = lambda: ast_service
    app.dependency_overrides[get_graph_service] = lambda: graph_service
    app.dependency_overrides[get_indexing_service] = lambda: indexing_service
    app.dependency_overrides[get_search_service] = lambda: search_service
    app.dependency_overrides[get_rag_service] = lambda: rag_service

    with TestClient(app) as client:
        yield client, settings, fake_state_db, fake_gen_client


def test_mermaid_label_sanitization() -> None:
    sanitized = _sanitize_mermaid_label('__init__(self, x: "a<b`c")')
    assert '"' not in sanitized
    assert "<" not in sanitized
    assert "`" not in sanitized
    assert "__init__" in sanitized


def test_phase5_rag_explain_path_onboarding_and_state_restoration(rag_test_client) -> None:
    client, settings, fake_state_db, fake_gen = rag_test_client

    # Run Phases 1 -> 2 -> 3 -> 4
    r1 = client.post("/api/repository/analyze", json={"repository_url": "https://github.com/demo/rag-app"})
    assert r1.status_code == 200
    repo_id = r1.json()["repository"]["id"]

    assert client.post(f"/api/repository/{repo_id}/analyze-code").status_code == 200
    assert client.post(f"/api/repository/{repo_id}/analyze-graph").status_code == 200
    assert client.post(f"/api/repository/{repo_id}/index-code").status_code == 200

    # 1. Verify GET /api/repositories lists the persisted repository
    list_res = client.get("/api/repositories")
    assert list_res.status_code == 200
    list_data = list_res.json()
    assert list_data["total"] == 1
    assert list_data["repositories"][0]["repository_id"] == repo_id
    assert list_data["repositories"][0]["has_ast_analysis"] is True
    assert list_data["repositories"][0]["has_dependency_graph"] is True
    assert list_data["repositories"][0]["has_semantic_index"] is True

    # 2. Verify ephemeral disk restoration from MongoDB
    workspace = settings.get_storage_dir() / repo_id
    (workspace / "manifest.json").unlink()
    (workspace / "ast_analysis.json").unlink()
    (workspace / "dependency_graph.json").unlink()

    assert client.get(f"/api/repository/{repo_id}").status_code == 200
    assert (workspace / "manifest.json").is_file()
    assert client.get(f"/api/repository/{repo_id}/analysis").status_code == 200
    assert (workspace / "ast_analysis.json").is_file()
    assert client.get(f"/api/repository/{repo_id}/graph").status_code == 200
    assert (workspace / "dependency_graph.json").is_file()

    # 3. Verify POST /ask performs Vector Search + BFS expansion + Gemini 2.5 Flash
    ask_res = client.post(
        f"/api/repository/{repo_id}/ask",
        json={"question": "How does user login authentication work?", "top_k": 3},
    )
    assert ask_res.status_code == 200
    ask_data = ask_res.json()
    assert ask_data["repository_id"] == repo_id
    assert len(ask_data["citations"]) >= 1
    assert len(ask_data["structural_context"]["nodes"]) >= 1
    assert ask_data["mermaid_diagram"].startswith("graph TD")
    assert "Authentication is handled by" in ask_data["answer"]
    # Prompt sent to Gemini included structural BFS context
    assert "Structural Dependency & Call Graph Context" in fake_gen.calls[-1]["contents"]
    assert fake_gen.calls[-1]["model"] == "gemini-2.5-flash"

    # 4. Verify POST /explain-path
    path_res = client.post(
        f"/api/repository/{repo_id}/explain-path",
        json={
            "source": "function:src/main.py:login",
            "target": "function:src/auth.py:verify_token",
        },
    )
    assert path_res.status_code == 200
    path_data = path_res.json()
    assert path_data["path_exists"] is True
    assert path_data["length"] == 2
    assert path_data["path"] == [
        "function:src/main.py:login",
        "method:src/auth.py:AuthService.authenticate",
        "function:src/auth.py:verify_token",
    ]
    assert len(path_data["steps"]) == 3
    assert "def login" in path_data["steps"][0]["code"]
    assert path_data["mermaid_diagram"].startswith("graph TD")

    # Disconnected / reverse path returns path_exists=False
    no_path_res = client.post(
        f"/api/repository/{repo_id}/explain-path",
        json={
            "source": "function:src/auth.py:verify_token",
            "target": "function:src/main.py:login",
        },
    )
    assert no_path_res.status_code == 200
    assert no_path_res.json()["path_exists"] is False

    # 5. Verify GET /onboarding + caching
    onboard_res = client.get(f"/api/repository/{repo_id}/onboarding")
    assert onboard_res.status_code == 200
    onboard_data = onboard_res.json()
    assert "## Overview" in onboard_data["guide_markdown"]
    assert onboard_data["mermaid_diagram"].startswith("graph TD")
    assert (workspace / "onboarding.json").is_file()

    # Second call uses cache without calling Gemini again
    calls_before = len(fake_gen.calls)
    assert client.get(f"/api/repository/{repo_id}/onboarding").status_code == 200
    assert len(fake_gen.calls) == calls_before

    # refresh=true regenerates
    assert client.get(f"/api/repository/{repo_id}/onboarding?refresh=true").status_code == 200
    assert len(fake_gen.calls) == calls_before + 1


def test_cors_headers_allow_vite_and_vercel(rag_test_client) -> None:
    client, _settings, _db, _gen = rag_test_client

    r_local = client.options(
        "/api/health",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert r_local.headers.get("access-control-allow-origin") == "http://localhost:5173"

    r_vercel = client.options(
        "/api/health",
        headers={
            "Origin": "https://codepath-ai-demo.vercel.app",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert r_vercel.headers.get("access-control-allow-origin") == "https://codepath-ai-demo.vercel.app"

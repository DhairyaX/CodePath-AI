"""Integration and API tests for Phase 2 AST analysis endpoints."""

import json
from pathlib import Path

from fastapi.testclient import TestClient
import httpx
import pytest

from app.api.routes.analysis import get_ast_analysis_service
from app.api.routes.repository import get_inventory_service
from app.core.config import Settings, get_settings
from app.main import create_app
from app.services.ast_service import ASTAnalysisService
from app.services.github_service import GitHubService
from app.services.inventory_service import RepositoryInventoryService
from tests.conftest import build_zip_bytes


@pytest.fixture
def analysis_client(test_settings: Settings):
    """Create a TestClient backed by a mocked multi-file Python GitHub repository."""
    sample_zip = build_zip_bytes(
        {
            "demo-repo-sha123/": b"",
            "demo-repo-sha123/README.md": "# Demo Repo\n",
            "demo-repo-sha123/src/__init__.py": "",
            "demo-repo-sha123/src/main.py": '''"""Main module."""
from fastapi import FastAPI
from .service import Worker

app = FastAPI()

@app.get("/")
async def root() -> dict:
    """Root endpoint."""
    worker = Worker()
    return worker.run()
''',
            "demo-repo-sha123/src/service.py": '''"""Worker service."""
class BaseWorker:
    def run(self):
        return {"ok": True}

class Worker(BaseWorker):
    def run(self):
        return super().run()
''',
            "demo-repo-sha123/src/broken.py": "def oops(:\n    pass\n",
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/demo/repo":
            return httpx.Response(200, json={"default_branch": "main", "private": False, "size": 20})
        if request.url.path == "/repos/demo/repo/zipball/main":
            return httpx.Response(200, content=sample_zip)
        return httpx.Response(404)

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    inventory_service = RepositoryInventoryService(
        settings=test_settings,
        github_service=GitHubService(settings=test_settings, http_client=mock_http),
    )
    ast_service = ASTAnalysisService(settings=test_settings, inventory_service=inventory_service)

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_inventory_service] = lambda: inventory_service
    app.dependency_overrides[get_ast_analysis_service] = lambda: ast_service

    with TestClient(app) as client:
        yield client, test_settings


def test_full_ast_analysis_persistence_and_file_endpoints(analysis_client) -> None:
    client, settings = analysis_client

    # Step 1: Ingest via Phase 1 endpoint
    ingest_res = client.post(
        "/api/repository/analyze",
        json={"repository_url": "https://github.com/demo/repo"},
    )
    assert ingest_res.status_code == 200
    repo_id = ingest_res.json()["repository"]["id"]

    # Step 2: Before analysis runs, GET /analysis returns 404
    missing_analysis = client.get(f"/api/repository/{repo_id}/analysis")
    assert missing_analysis.status_code == 404
    assert missing_analysis.json()["error"]["code"] == "analysis_not_found"

    # Step 3: Trigger Phase 2 AST analysis
    analyze_code_res = client.post(f"/api/repository/{repo_id}/analyze-code")
    assert analyze_code_res.status_code == 200
    report = analyze_code_res.json()

    assert report["repository_id"] == repo_id
    assert report["analysis"]["status"] == "completed_with_errors"
    assert report["analysis"]["total_files"] == 4
    assert report["analysis"]["analyzed_files"] == 3
    assert report["analysis"]["failed_files"] == 1
    assert report["analysis"]["skipped_files"] == 0

    stats = report["statistics"]
    assert stats["total_functions"] == 1
    assert stats["total_classes"] == 2
    assert stats["total_methods"] == 2
    assert stats["total_async_functions"] == 1
    assert stats["total_imports"] == 2
    assert stats["total_decorated_functions_and_methods"] == 1
    assert stats["total_inheritance_declarations"] == 1
    assert stats["includes_nested_definitions"] is True

    assert len(report["errors"]) == 1
    assert report["errors"][0]["file_path"] == "src/broken.py"
    assert report["errors"][0]["error_category"] == "syntax_error"

    # Verify ast_analysis.json persisted on disk inside workspace
    analysis_file = Path(settings.REPOSITORY_STORAGE_PATH) / repo_id / "ast_analysis.json"
    assert analysis_file.is_file()
    persisted = json.loads(analysis_file.read_text(encoding="utf-8"))
    assert persisted["repository_id"] == repo_id

    # Step 4: Retrieve persisted analysis report without re-running
    get_analysis_res = client.get(f"/api/repository/{repo_id}/analysis")
    assert get_analysis_res.status_code == 200
    assert get_analysis_res.json() == report

    # Step 5: Retrieve individual file analysis
    file_res = client.get(
        f"/api/repository/{repo_id}/analysis/file",
        params={"path": "src/main.py"},
    )
    assert file_res.status_code == 200
    main_mod = file_res.json()
    assert main_mod["file_path"] == "src/main.py"
    assert main_mod["module_name"] == "src.main"
    assert main_mod["functions"][0]["name"] == "root"
    assert main_mod["functions"][0]["function_type"] == "async"

    # Step 6: Missing file in analyzed repository returns 404
    missing_file_res = client.get(
        f"/api/repository/{repo_id}/analysis/file",
        params={"path": "src/does_not_exist.py"},
    )
    assert missing_file_res.status_code == 404
    assert missing_file_res.json()["error"]["code"] == "analysis_file_not_found"


@pytest.mark.parametrize(
    "unsafe_path",
    [
        "../../etc/passwd",
        "../manifest.json",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
        "src/../../secret.py",
    ],
)
def test_file_analysis_path_traversal_blocked(analysis_client, unsafe_path: str) -> None:
    client, _settings = analysis_client

    ingest_res = client.post(
        "/api/repository/analyze",
        json={"repository_url": "https://github.com/demo/repo"},
    )
    repo_id = ingest_res.json()["repository"]["id"]
    client.post(f"/api/repository/{repo_id}/analyze-code")

    res = client.get(
        f"/api/repository/{repo_id}/analysis/file",
        params={"path": unsafe_path},
    )
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "invalid_file_path"


def test_missing_repository_handling_for_analysis_endpoints(analysis_client) -> None:
    client, _settings = analysis_client

    res_post = client.post("/api/repository/missing-repo-123/analyze-code")
    assert res_post.status_code == 404
    assert res_post.json()["error"]["code"] == "repository_not_found"

    res_get = client.get("/api/repository/missing-repo-123/analysis")
    assert res_get.status_code == 404
    assert res_get.json()["error"]["code"] == "repository_not_found"

    res_file = client.get(
        "/api/repository/missing-repo-123/analysis/file",
        params={"path": "main.py"},
    )
    assert res_file.status_code == 404
    assert res_file.json()["error"]["code"] == "repository_not_found"

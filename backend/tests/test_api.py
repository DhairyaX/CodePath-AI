"""End-to-end API tests using FastAPI TestClient and mocked GitHub HTTP transport."""

import json
from pathlib import Path

from fastapi.testclient import TestClient
import httpx
import pytest

from app.api.routes.repository import get_inventory_service
from app.core.config import Settings, get_settings
from app.main import create_app
from app.services.github_service import GitHubService
from app.services.inventory_service import RepositoryInventoryService
from tests.conftest import build_zip_bytes


@pytest.fixture
def api_client(test_settings: Settings):
    """Create a FastAPI TestClient wired with isolated settings and mocked GitHub transport."""
    sample_zip = build_zip_bytes(
        {
            "psf-requests-12345/": b"",
            "psf-requests-12345/README.md": "# Requests\n",
            "psf-requests-12345/src/requests/__init__.py": "__version__ = '2.32.0'\n",
            "psf-requests-12345/src/requests/api.py": "def get(url):\n    return url\n",
            "psf-requests-12345/src/requests/models.py": "class Response:\n    pass\n",
            "psf-requests-12345/.git/config": "[core]\n",
            "psf-requests-12345/__pycache__/api.cpython-311.pyc": b"\x00\x01",
        }
    )
    empty_py_zip = build_zip_bytes(
        {
            "owner-docs-123/README.md": "# Docs only\n",
        }
    )

    call_counter = {"github_calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        call_counter["github_calls"] += 1
        if request.url.path == "/repos/psf/requests":
            return httpx.Response(200, json={"default_branch": "main", "private": False, "size": 50})
        if request.url.path == "/repos/psf/requests/zipball/main":
            return httpx.Response(200, content=sample_zip)
        if request.url.path == "/repos/owner/docs-only":
            return httpx.Response(200, json={"default_branch": "main", "private": False, "size": 10})
        if request.url.path == "/repos/owner/docs-only/zipball/main":
            return httpx.Response(200, content=empty_py_zip)
        return httpx.Response(404, json={"message": "Not Found"})

    mock_http_client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_inventory_service] = lambda: RepositoryInventoryService(
        settings=test_settings,
        github_service=GitHubService(settings=test_settings, http_client=mock_http_client),
    )

    with TestClient(app) as client:
        yield client, test_settings, call_counter


def test_health_endpoint(api_client) -> None:
    client, _settings, _counter = api_client
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "application": "CodePath AI",
    }


def test_docs_and_openapi_accessible(api_client) -> None:
    client, _settings, _counter = api_client
    docs_res = client.get("/docs")
    assert docs_res.status_code == 200

    openapi_res = client.get("/openapi.json")
    assert openapi_res.status_code == 200
    paths = openapi_res.json()["paths"]
    assert "/api/health" in paths
    assert "/api/repository/analyze" in paths
    assert "/api/repository/{repository_id}" in paths


def test_analyze_and_retrieve_repository_inventory(api_client) -> None:
    client, settings, call_counter = api_client

    analyze_res = client.post(
        "/api/repository/analyze",
        json={"repository_url": "https://github.com/psf/requests.git/"},
    )
    assert analyze_res.status_code == 200
    data = analyze_res.json()

    repo = data["repository"]
    assert repo["owner"] == "psf"
    assert repo["name"] == "requests"
    assert repo["url"] == "https://github.com/psf/requests"
    assert repo["default_branch"] == "main"
    assert repo["status"] == "completed"
    assert repo["id"].startswith("psf-requests-")

    stats = data["statistics"]
    assert stats["total_files"] == 4
    assert stats["python_files"] == 3
    assert stats["total_python_size_bytes"] > 0

    python_paths = [f["path"] for f in data["python_files"]]
    assert python_paths == [
        "src/requests/__init__.py",
        "src/requests/api.py",
        "src/requests/models.py",
    ]
    assert data["ingestion_status"] == "completed"
    assert "src" in data["directory_structure"]
    assert ".git" not in data["directory_structure"]

    # Verify manifest persisted on disk
    storage_dir = Path(settings.REPOSITORY_STORAGE_PATH)
    manifest_file = storage_dir / repo["id"] / "manifest.json"
    assert manifest_file.is_file()
    persisted = json.loads(manifest_file.read_text(encoding="utf-8"))
    assert persisted["repository"]["id"] == repo["id"]

    # Retrieve previously processed repository without calling GitHub again
    calls_before_get = call_counter["github_calls"]
    get_res = client.get(f"/api/repository/{repo['id']}")
    assert get_res.status_code == 200
    assert call_counter["github_calls"] == calls_before_get
    assert get_res.json() == data


def test_analyze_invalid_url_returns_400_without_leaking_paths(api_client) -> None:
    client, _settings, _counter = api_client
    res = client.post(
        "/api/repository/analyze",
        json={"repository_url": "https://gitlab.com/user/repo"},
    )
    assert res.status_code == 400
    body = res.json()
    assert body["error"]["code"] == "invalid_repository_url"
    assert "Users" not in res.text


def test_analyze_empty_payload_returns_422(api_client) -> None:
    client, _settings, _counter = api_client
    res = client.post("/api/repository/analyze", json={"repository_url": "   "})
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "validation_error"


def test_analyze_nonexistent_repo_returns_404(api_client) -> None:
    client, _settings, _counter = api_client
    res = client.post(
        "/api/repository/analyze",
        json={"repository_url": "https://github.com/psf/does-not-exist"},
    )
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "repository_not_found"


def test_analyze_repo_without_python_files_cleans_up_workspace(api_client) -> None:
    client, settings, _counter = api_client
    res = client.post(
        "/api/repository/analyze",
        json={"repository_url": "https://github.com/owner/docs-only"},
    )
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "no_python_files"
    # Failed ingestion should not leave stale directories behind
    storage_dir = Path(settings.REPOSITORY_STORAGE_PATH)
    assert list(storage_dir.iterdir()) == []


def test_get_missing_repository_returns_404(api_client) -> None:
    client, _settings, _counter = api_client
    res = client.get("/api/repository/nonexistent-repo-12345")
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "repository_not_found"


def test_get_invalid_repository_id_returns_400(api_client) -> None:
    client, _settings, _counter = api_client
    res = client.get("/api/repository/..invalid")
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "invalid_repository_id"

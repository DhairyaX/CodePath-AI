"""Integration and API tests for Phase 3 dependency graph endpoints."""

import json
from pathlib import Path

from fastapi.testclient import TestClient
import httpx
import pytest

from app.api.routes.analysis import get_ast_analysis_service
from app.api.routes.graph import get_graph_service
from app.api.routes.repository import get_inventory_service
from app.core.config import Settings, get_settings
from app.main import create_app
from app.services.ast_service import ASTAnalysisService
from app.services.github_service import GitHubService
from app.services.graph_service import GraphService
from app.services.inventory_service import RepositoryInventoryService
from tests.conftest import build_zip_bytes


@pytest.fixture
def graph_api_client(test_settings: Settings):
    """Create TestClient wired with Phase 1, Phase 2, and Phase 3 services."""
    sample_zip = build_zip_bytes(
        {
            "app-repo-1/": b"",
            "app-repo-1/src/__init__.py": "",
            "app-repo-1/src/main.py": '''
from .services.auth import AuthService

def login(auth: AuthService):
    return auth.authenticate()
''',
            "app-repo-1/src/services/__init__.py": "",
            "app-repo-1/src/services/auth.py": '''
from ..db import fetch_user

class AuthService:
    def authenticate(self):
        return fetch_user()
''',
            "app-repo-1/src/db.py": '''
def fetch_user():
    return {"user": "alice"}
''',
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/demo/app":
            return httpx.Response(200, json={"default_branch": "main", "private": False, "size": 20})
        if request.url.path == "/repos/demo/app/zipball/main":
            return httpx.Response(200, content=sample_zip)
        return httpx.Response(404)

    mock_http = httpx.Client(transport=httpx.MockTransport(handler))
    inventory_service = RepositoryInventoryService(
        settings=test_settings,
        github_service=GitHubService(settings=test_settings, http_client=mock_http),
    )
    ast_service = ASTAnalysisService(settings=test_settings, inventory_service=inventory_service)
    graph_service = GraphService(settings=test_settings, ast_service=ast_service)

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_inventory_service] = lambda: inventory_service
    app.dependency_overrides[get_ast_analysis_service] = lambda: ast_service
    app.dependency_overrides[get_graph_service] = lambda: graph_service

    with TestClient(app) as client:
        yield client, test_settings


def test_graph_endpoints_end_to_end(graph_api_client) -> None:
    client, settings = graph_api_client

    # Phase 1: Ingest
    ingest_res = client.post(
        "/api/repository/analyze",
        json={"repository_url": "https://github.com/demo/app"},
    )
    assert ingest_res.status_code == 200
    repo_id = ingest_res.json()["repository"]["id"]

    # Calling analyze-graph before Phase 2 AST analysis must fail with 404 analysis_not_found
    premature_graph = client.post(f"/api/repository/{repo_id}/analyze-graph")
    assert premature_graph.status_code == 404
    assert premature_graph.json()["error"]["code"] == "analysis_not_found"

    # Phase 2: AST analysis
    ast_res = client.post(f"/api/repository/{repo_id}/analyze-code")
    assert ast_res.status_code == 200

    # Calling GET /graph before POST /analyze-graph returns 404 graph_not_found
    missing_graph = client.get(f"/api/repository/{repo_id}/graph")
    assert missing_graph.status_code == 404
    assert missing_graph.json()["error"]["code"] == "graph_not_found"

    # Phase 3: Generate graph
    gen_res = client.post(f"/api/repository/{repo_id}/analyze-graph")
    assert gen_res.status_code == 200
    gen_data = gen_res.json()
    assert gen_data["repository_id"] == repo_id
    assert gen_data["status"] == "completed"
    assert gen_data["node_count"] == 9  # 5 modules + 2 functions + 1 class + 1 method
    assert gen_data["statistics"]["import_edges"] == 2
    assert gen_data["statistics"]["call_edges"] == 2

    # Verify dependency_graph.json persisted on disk
    graph_file = Path(settings.REPOSITORY_STORAGE_PATH) / repo_id / "dependency_graph.json"
    assert graph_file.is_file()
    persisted = json.loads(graph_file.read_text(encoding="utf-8"))
    assert persisted["repository_id"] == repo_id

    # Endpoint 2: GET /graph
    get_graph_res = client.get(f"/api/repository/{repo_id}/graph")
    assert get_graph_res.status_code == 200
    assert len(get_graph_res.json()["nodes"]) == 9

    # Endpoint 3: GET /graph/statistics
    stats_res = client.get(f"/api/repository/{repo_id}/graph/statistics")
    assert stats_res.status_code == 200
    assert stats_res.json()["statistics"]["resolved_calls"] == 2

    # Endpoint 4: GET /graph/node/{node_id} (including slashes and colons)
    node_res = client.get(f"/api/repository/{repo_id}/graph/node/function:src/main.py:login")
    assert node_res.status_code == 200
    node_data = node_res.json()
    assert node_data["node"]["name"] == "login"
    assert len(node_data["outgoing_edges"]) == 1
    assert (
        node_data["outgoing_edges"][0]["target"]
        == "method:src/services/auth.py:AuthService.authenticate"
    )

    # Missing node returns 404
    bad_node = client.get(f"/api/repository/{repo_id}/graph/node/function:src/main.py:missing")
    assert bad_node.status_code == 404
    assert bad_node.json()["error"]["code"] == "graph_node_not_found"

    # Endpoint 5: GET /graph/traverse
    trav_res = client.get(
        f"/api/repository/{repo_id}/graph/traverse",
        params={
            "start_node": "function:src/main.py:login",
            "algorithm": "bfs",
            "relationship_type": "calls",
        },
    )
    assert trav_res.status_code == 200
    assert [n["id"] for n in trav_res.json()["visited_nodes"]] == [
        "function:src/main.py:login",
        "method:src/services/auth.py:AuthService.authenticate",
        "function:src/db.py:fetch_user",
    ]

    # Endpoint 6: GET /graph/shortest-path
    sp_res = client.get(
        f"/api/repository/{repo_id}/graph/shortest-path",
        params={
            "source": "function:src/main.py:login",
            "target": "function:src/db.py:fetch_user",
        },
    )
    assert sp_res.status_code == 200
    assert sp_res.json()["path_exists"] is True
    assert sp_res.json()["length"] == 2

    # Endpoint 7: GET /graph/cycles
    cycles_res = client.get(f"/api/repository/{repo_id}/graph/cycles")
    assert cycles_res.status_code == 200
    assert cycles_res.json()["is_acyclic"] is True
    assert cycles_res.json()["has_cycles"] is False
    assert cycles_res.json()["cycle_count"] == 0

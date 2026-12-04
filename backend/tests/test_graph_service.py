"""Unit tests for Phase 3 NetworkX graph construction, resolution, and algorithms."""

from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.exceptions import AnalysisNotFoundError, GraphNodeNotFoundError, InvalidGraphQueryError
from app.schemas.ast_analysis import (
    AnalysisStatistics,
    AnalysisSummary,
    RepositoryAnalysisResponse,
)
from app.schemas.graph import RepositoryGraphResponse
from app.schemas.repository import (
    PythonFileInfo,
    RepositoryInventoryResponse,
    RepositoryMetadata,
    RepositoryStatistics,
)
from app.services.ast_service import ASTAnalysisService, analyze_python_source
from app.services.graph_service import (
    GraphService,
    _RepositoryGraphBuilder,
    reconstruct_networkx_views,
)


def _make_ast_report(repo_id: str, files: dict[str, str]) -> RepositoryAnalysisResponse:
    modules = [analyze_python_source(code, file_path=path) for path, code in files.items()]
    return RepositoryAnalysisResponse(
        repository_id=repo_id,
        analysis=AnalysisSummary(
            status="completed",
            analyzed_at=datetime.now(timezone.utc),
            total_files=len(modules),
            analyzed_files=len(modules),
            failed_files=0,
            skipped_files=0,
        ),
        statistics=AnalysisStatistics(),
        modules=modules,
        errors=[],
    )


def test_nodes_containment_imports_calls_inheritance_and_uniqueness() -> None:
    files = {
        "src/app/__init__.py": "",
        "src/app/main.py": '''
import os
from fastapi import FastAPI
from .services.auth import AuthService, helper as auth_helper

def run():
    return 1

def login(auth: AuthService):
    auth.authenticate()
    return auth_helper()
''',
        "src/app/services/__init__.py": "",
        "src/app/services/base.py": '''
class BaseService:
    def audit(self):
        return True
''',
        "src/app/services/auth.py": '''
from .base import BaseService
from ..db import find_user

def run():
    return 2

def helper():
    return find_user()

class AuthService(BaseService):
    def authenticate(self):
        self.audit()
        return self.verify()

    def verify(self):
        return helper()
''',
        "src/app/db.py": '''
def find_user():
    return {"id": 1}
''',
    }

    report = _make_ast_report("demo-repo-1", files)
    graph_report = _RepositoryGraphBuilder(report).build()

    node_ids = {n.id for n in graph_report.nodes}
    assert "module:src/app/main.py" in node_ids
    assert "function:src/app/main.py:run" in node_ids
    assert "function:src/app/services/auth.py:run" in node_ids
    assert "class:src/app/services/auth.py:AuthService" in node_ids
    assert "method:src/app/services/auth.py:AuthService.authenticate" in node_ids

    edges_set = {(e.source, e.target, e.edge_type) for e in graph_report.edges}

    # Module containment & class membership
    assert ("module:src/app/main.py", "function:src/app/main.py:login", "contains") in edges_set
    assert (
        "module:src/app/services/auth.py",
        "class:src/app/services/auth.py:AuthService",
        "contains",
    ) in edges_set
    assert (
        "class:src/app/services/auth.py:AuthService",
        "method:src/app/services/auth.py:AuthService.authenticate",
        "contains",
    ) in edges_set

    # Relative & internal imports resolved; external imports excluded from import edges
    assert ("module:src/app/main.py", "module:src/app/services/auth.py", "imports") in edges_set
    assert ("module:src/app/services/auth.py", "module:src/app/services/base.py", "imports") in edges_set
    assert ("module:src/app/services/auth.py", "module:src/app/db.py", "imports") in edges_set

    unresolved_import_mods = {u.module for u in graph_report.unresolved_imports}
    assert "os" in unresolved_import_mods
    assert "fastapi" in unresolved_import_mods

    # Inheritance resolved
    assert (
        "class:src/app/services/auth.py:AuthService",
        "class:src/app/services/base.py:BaseService",
        "inherits",
    ) in edges_set

    # Call resolution (typed param, cross-module alias, self inherited, self local)
    assert (
        "function:src/app/main.py:login",
        "method:src/app/services/auth.py:AuthService.authenticate",
        "calls",
    ) in edges_set
    assert (
        "function:src/app/main.py:login",
        "function:src/app/services/auth.py:helper",
        "calls",
    ) in edges_set
    assert (
        "method:src/app/services/auth.py:AuthService.authenticate",
        "method:src/app/services/base.py:BaseService.audit",
        "calls",
    ) in edges_set
    assert (
        "method:src/app/services/auth.py:AuthService.authenticate",
        "method:src/app/services/auth.py:AuthService.verify",
        "calls",
    ) in edges_set
    assert (
        "function:src/app/services/auth.py:helper",
        "function:src/app/db.py:find_user",
        "calls",
    ) in edges_set


def test_ambiguous_and_unresolved_calls_preserved() -> None:
    files = {
        "a.py": '''
class ProviderA:
    def send(self):
        return "a"
''',
        "b.py": '''
class ProviderB:
    def send(self):
        return "b"
''',
        "main.py": '''
from typing import Union
from a import ProviderA
from b import ProviderB

def dispatch(provider: Union[ProviderA, ProviderB], unknown_client):
    provider.send()
    unknown_client.send()
    print("done")
''',
    }

    graph_report = _RepositoryGraphBuilder(_make_ast_report("ambig-1", files)).build()

    assert graph_report.statistics.ambiguous_calls == 1
    assert graph_report.ambiguous_calls[0].call_name == "send"
    assert sorted(graph_report.ambiguous_calls[0].candidate_targets) == [
        "method:a.py:ProviderA.send",
        "method:b.py:ProviderB.send",
    ]

    unresolved_names = {u.call_name for u in graph_report.unresolved_calls}
    assert "send" in unresolved_names  # unknown_client.send()
    assert "print" in unresolved_names  # builtin print()


def test_algorithms_cycles_components_traversal_shortest_path_and_reconstruction(
    test_settings: Settings,
) -> None:
    repo_id = "algo-repo-123"
    workspace = test_settings.get_storage_dir() / repo_id
    source_dir = workspace / "source"
    source_dir.mkdir(parents=True)

    files = {
        "a.py": "from b import step_b\ndef step_a():\n    return step_b()\n",
        "b.py": "from c import step_c\ndef step_b():\n    return step_c()\n",
        "c.py": "from a import step_a\ndef step_c():\n    return 1\n",
        "isolated.py": "def standalone():\n    return 0\n",
    }
    py_infos = []
    for rel, code in files.items():
        fpath = source_dir / rel
        fpath.write_text(code, encoding="utf-8")
        py_infos.append(PythonFileInfo(path=rel, name=rel, size=len(code.encode("utf-8"))))

    manifest = RepositoryInventoryResponse(
        repository=RepositoryMetadata(
            id=repo_id,
            name="algo",
            owner="demo",
            url="https://github.com/demo/algo",
            default_branch="main",
            ingested_at=datetime.now(timezone.utc),
            status="completed",
        ),
        statistics=RepositoryStatistics(
            total_files=len(py_infos),
            python_files=len(py_infos),
            total_python_size_bytes=sum(p.size for p in py_infos),
        ),
        python_files=py_infos,
        directory_structure={},
    )
    (workspace / "manifest.json").write_text(manifest.model_dump_json(), encoding="utf-8")

    ast_service = ASTAnalysisService(settings=test_settings)
    ast_service.analyze_repository(repo_id)

    graph_service = GraphService(settings=test_settings, ast_service=ast_service)
    gen = graph_service.generate_graph(repo_id)
    assert gen.node_count == 8  # 4 modules + 4 functions
    assert gen.edge_count == 9  # 4 contains + 3 imports + 2 calls

    loaded = graph_service.get_graph(repo_id)
    assert isinstance(loaded, RepositoryGraphResponse)

    # Verify NetworkX graph reconstruction from JSON
    views = reconstruct_networkx_views(loaded)
    assert views["module_dependency"].number_of_nodes() == 4
    assert views["module_dependency"].number_of_edges() == 3
    assert views["function_call"].number_of_edges() == 2

    # Connected components (a-b-c and isolated)
    assert loaded.insights.module_connected_components.component_count == 2
    assert loaded.insights.call_connected_components.component_count == 2

    # Cycle detection
    cycles = graph_service.detect_cycles(repo_id)
    assert cycles.has_cycles is True
    assert cycles.is_acyclic is False
    assert cycles.cycle_count == 1
    assert cycles.cycles[0].modules == ["module:a.py", "module:b.py", "module:c.py"]

    # Shortest path in function call graph
    sp = graph_service.find_shortest_path(
        repo_id,
        source="function:a.py:step_a",
        target="function:c.py:step_c",
    )
    assert sp.path_exists is True
    assert sp.length == 2
    assert sp.path == [
        "function:a.py:step_a",
        "function:b.py:step_b",
        "function:c.py:step_c",
    ]

    # Disconnected shortest path
    no_sp = graph_service.find_shortest_path(
        repo_id,
        source="function:a.py:step_a",
        target="function:isolated.py:standalone",
    )
    assert no_sp.path_exists is False
    assert no_sp.path == []

    # BFS & DFS traversal
    bfs = graph_service.traverse_graph(
        repo_id,
        start_node="function:a.py:step_a",
        algorithm="bfs",
        relationship_type="calls",
    )
    assert [n.id for n in bfs.visited_nodes] == [
        "function:a.py:step_a",
        "function:b.py:step_b",
        "function:c.py:step_c",
    ]
    assert bfs.depths["function:c.py:step_c"] == 2

    dfs_limited = graph_service.traverse_graph(
        repo_id,
        start_node="function:a.py:step_a",
        algorithm="dfs",
        relationship_type="calls",
        max_depth=1,
    )
    assert [n.id for n in dfs_limited.visited_nodes] == [
        "function:a.py:step_a",
        "function:b.py:step_b",
    ]

    # Invalid queries & missing nodes
    with pytest.raises(InvalidGraphQueryError):
        graph_service.traverse_graph(repo_id, start_node="function:a.py:step_a", algorithm="invalid")
    with pytest.raises(GraphNodeNotFoundError):
        graph_service.traverse_graph(repo_id, start_node="function:missing.py:nope", algorithm="bfs")


def test_missing_ast_report_raises_analysis_not_found(test_settings: Settings) -> None:
    repo_id = "no-ast-yet-123"
    workspace = test_settings.get_storage_dir() / repo_id
    workspace.mkdir(parents=True)
    manifest = RepositoryInventoryResponse(
        repository=RepositoryMetadata(
            id=repo_id,
            name="demo",
            owner="owner",
            url="https://github.com/owner/demo",
            default_branch="main",
            ingested_at=datetime.now(timezone.utc),
            status="completed",
        ),
        statistics=RepositoryStatistics(total_files=1, python_files=1, total_python_size_bytes=10),
        python_files=[PythonFileInfo(path="a.py", name="a.py", size=10)],
        directory_structure={},
    )
    (workspace / "manifest.json").write_text(manifest.model_dump_json(), encoding="utf-8")

    graph_service = GraphService(settings=test_settings)
    with pytest.raises(AnalysisNotFoundError):
        graph_service.generate_graph(repo_id)

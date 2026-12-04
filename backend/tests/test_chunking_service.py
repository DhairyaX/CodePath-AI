"""Unit tests for Phase 4 AST-guided Python code chunking."""

from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.core.config import Settings
from app.core.exceptions import NoPythonFilesError
from app.schemas.ast_analysis import (
    AnalysisStatistics,
    AnalysisSummary,
    RepositoryAnalysisResponse,
)
from app.services.ast_service import analyze_python_source
from app.services.chunking_service import CodeChunkingService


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


def test_chunk_functions_async_classes_and_module_code(tmp_path: Path) -> None:
    files = {
        "app/service.py": '''"""Service module."""

import os
from fastapi import FastAPI

APP_TITLE = "Demo"

def helper(x: int) -> int:
    """Double input."""
    return x * 2

async def fetch_data(url: str) -> str:
    """Fetch remote URL."""
    return url

class SmallService:
    """Compact service class."""
    def run(self) -> int:
        return helper(2)
''',
        "app/empty.py": "   \n\n",
    }
    for rel, code in files.items():
        fpath = tmp_path / rel
        fpath.parent.mkdir(parents=True, exist_ok=True)
        fpath.write_text(code, encoding="utf-8")

    settings = Settings(REPOSITORY_STORAGE_PATH=str(tmp_path), CHUNK_MAX_CHARS=4000)
    service = CodeChunkingService(settings=settings)
    chunks = service.chunk_repository(
        repository_id="repo-1",
        repository_name="demo",
        source_dir=tmp_path,
        ast_report=_make_ast_report("repo-1", files),
    )

    types_by_name = {(c.chunk_type, c.symbol_name): c for c in chunks}
    assert ("module", "service.py") in types_by_name
    assert ("function", "helper") in types_by_name
    assert ("async_function", "fetch_data") in types_by_name
    assert ("class", "SmallService") in types_by_name
    # Reasonable-size class stays intact without duplicate method chunks
    assert not any(c.chunk_type == "method" for c in chunks)

    helper_chunk = types_by_name[("function", "helper")]
    assert helper_chunk.docstring == "Double input."
    assert helper_chunk.start_line == 8
    assert helper_chunk.end_line == 10
    assert "def helper(x: int) -> int:" in helper_chunk.code
    assert helper_chunk.imports == ["import os", "from fastapi import FastAPI"]
    assert len({c.chunk_id for c in chunks}) == len(chunks)


def test_large_class_splits_into_methods_and_large_function_splits_cleanly(tmp_path: Path) -> None:
    code = '''class LargeController:
    """Controller docstring."""
    VERSION = "1.0"

    def first_action(self) -> str:
        """First action."""
        line_one = "alpha_payload_value"
        line_two = "beta_payload_value"
        return line_one + line_two

    def second_action(self) -> str:
        """Second action."""
        return "second"


def huge_function() -> int:
    a = 1000000000000000000000000000
    b = 2000000000000000000000000000
    c = 3000000000000000000000000000
    d = 4000000000000000000000000000
    e = 5000000000000000000000000000
    f = 6000000000000000000000000000
    g = 7000000000000000000000000000
    return a + b + c + d + e + f + g
'''
    fpath = tmp_path / "large.py"
    fpath.write_text(code, encoding="utf-8")

    # Force splitting on classes/functions > 200 chars (minimum config CHUNK_MAX_CHARS is 500;
    # construct enough lines or override via model_construct for exact threshold testing).
    settings = Settings.model_construct(
        CHUNK_MAX_CHARS=220,
        CHUNK_OVERLAP_LINES=1,
        REPOSITORY_STORAGE_PATH=str(tmp_path),
    )
    service = CodeChunkingService(settings=settings)
    chunks = service.chunk_repository(
        repository_id="repo-2",
        repository_name="large-demo",
        source_dir=tmp_path,
        ast_report=_make_ast_report("repo-2", {"large.py": code}),
    )

    method_chunks = [c for c in chunks if c.chunk_type == "method"]
    assert [c.symbol_name for c in method_chunks] == ["first_action", "second_action"]
    assert any(c.chunk_type == "class" and c.symbol_name == "LargeController" for c in chunks)

    fn_parts = [c for c in chunks if c.chunk_type == "function" and c.symbol_name == "huge_function"]
    assert len(fn_parts) >= 2
    # Every line of huge_function must be preserved across its parts
    combined = "\n".join(p.code for p in fn_parts)
    assert "return a + b + c + d + e + f + g" in combined
    assert "a = 1000000000000000000000000000" in combined


def test_content_hash_changes_when_code_changes(tmp_path: Path) -> None:
    code_v1 = "def greet():\n    return 'hi'\n"
    code_v2 = "def greet():\n    return 'hello'\n"
    fpath = tmp_path / "mod.py"

    settings = Settings(REPOSITORY_STORAGE_PATH=str(tmp_path))
    service = CodeChunkingService(settings=settings)

    fpath.write_text(code_v1, encoding="utf-8")
    chunks_v1 = service.chunk_repository(
        repository_id="repo-hash",
        repository_name="demo",
        source_dir=tmp_path,
        ast_report=_make_ast_report("repo-hash", {"mod.py": code_v1}),
    )

    fpath.write_text(code_v2, encoding="utf-8")
    chunks_v2 = service.chunk_repository(
        repository_id="repo-hash",
        repository_name="demo",
        source_dir=tmp_path,
        ast_report=_make_ast_report("repo-hash", {"mod.py": code_v2}),
    )

    assert chunks_v1[0].content_hash != chunks_v2[0].content_hash


def test_only_empty_files_raises_no_python_files(tmp_path: Path) -> None:
    (tmp_path / "empty.py").write_text("", encoding="utf-8")
    settings = Settings(REPOSITORY_STORAGE_PATH=str(tmp_path))
    service = CodeChunkingService(settings=settings)

    with pytest.raises(NoPythonFilesError):
        service.chunk_repository(
            repository_id="repo-empty",
            repository_name="empty",
            source_dir=tmp_path,
            ast_report=_make_ast_report("repo-empty", {"empty.py": ""}),
        )

"""Tests for recursive Python file discovery, exclusion rules, and tree building."""

from pathlib import Path

import pytest

from app.core.exceptions import EmptyRepositoryError, NoPythonFilesError
from app.services.inventory_service import discover_repository_files


def test_discover_python_files_recursively_and_exclude_irrelevant_dirs(tmp_path: Path) -> None:
    # Valid source files
    (tmp_path / "README.md").write_bytes(b"# Sample Project")
    (tmp_path / "app.py").write_bytes(b"print('root')\n")
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "__init__.py").write_bytes(b"")
    (tmp_path / "src" / "pkg" / "core.py").write_bytes(b"def run():\n    return 42\n")

    # Ignored directories and cache/metadata files
    for ignored_dir in (
        ".git",
        "__pycache__",
        ".venv",
        "venv",
        "node_modules",
        ".pytest_cache",
        ".mypy_cache",
        "dist",
        "build",
        "demo.egg-info",
    ):
        d = tmp_path / ignored_dir
        d.mkdir(parents=True)
        (d / "ignored.py").write_text("x = 1\n", encoding="utf-8")

    (tmp_path / "src" / "pkg" / "__pycache__").mkdir()
    (tmp_path / "src" / "pkg" / "__pycache__" / "core.cpython-311.pyc").write_bytes(b"\x00\x01\x02")
    (tmp_path / ".DS_Store").write_bytes(b"\x00")

    total_files, python_files, tree = discover_repository_files(tmp_path)

    assert total_files == 4  # README.md, app.py, src/pkg/__init__.py, src/pkg/core.py
    assert [f.path for f in python_files] == [
        "app.py",
        "src/pkg/__init__.py",
        "src/pkg/core.py",
    ]
    assert python_files[0].name == "app.py"
    assert python_files[0].size == len("print('root')\n".encode("utf-8"))
    assert python_files[2].size == len("def run():\n    return 42\n".encode("utf-8"))

    assert "README.md" in tree
    assert "src" in tree
    assert "pkg" in tree["src"]
    assert tree["src"]["pkg"]["core.py"]["type"] == "file"
    assert ".git" not in tree
    assert "node_modules" not in tree
    assert "__pycache__" not in tree["src"]["pkg"]


def test_discover_skips_unreadable_and_binary_python_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    valid_py = tmp_path / "good.py"
    valid_py.write_text("x = 1\n", encoding="utf-8")

    binary_py = tmp_path / "binary.py"
    binary_py.write_bytes(b"\x00\x01\x02binary_blob")

    unreadable_py = tmp_path / "locked.py"
    unreadable_py.write_text("secret = 1\n", encoding="utf-8")

    original_open = Path.open

    def mocked_open(self: Path, *args, **kwargs):
        if self.name == "locked.py":
            raise PermissionError("Access denied")
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", mocked_open)

    total_files, python_files, _tree = discover_repository_files(tmp_path)

    assert [f.path for f in python_files] == ["good.py"]
    # binary.py and locked.py are skipped from python_files
    assert total_files == 1


def test_discover_empty_repository_raises(tmp_path: Path) -> None:
    with pytest.raises(EmptyRepositoryError):
        discover_repository_files(tmp_path)


def test_discover_repository_without_python_files_raises(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("Docs only", encoding="utf-8")
    (tmp_path / "index.js").write_text("console.log('hi');", encoding="utf-8")

    with pytest.raises(NoPythonFilesError):
        discover_repository_files(tmp_path)

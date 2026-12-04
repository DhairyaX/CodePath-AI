"""Shared fixtures and helpers for CodePath AI Phase 1 tests."""

import io
from pathlib import Path
import zipfile

import pytest

from app.core.config import Settings


def build_zip_bytes(entries: dict[str, bytes | str]) -> bytes:
    """Build an in-memory ZIP archive from a mapping of archive path -> content."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, content in entries.items():
            if path.endswith("/"):
                zf.writestr(path, b"")
            else:
                data = content.encode("utf-8") if isinstance(content, str) else content
                zf.writestr(path, data)
    return buffer.getvalue()


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    """Create isolated Settings using a temporary storage directory."""
    storage_dir = tmp_path / "repositories"
    storage_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        REPOSITORY_STORAGE_PATH=str(storage_dir),
        MAX_REPOSITORY_SIZE_MB=5,
        MAX_EXTRACTED_FILES=500,
        REQUEST_TIMEOUT=5.0,
        GITHUB_TOKEN=None,
    )

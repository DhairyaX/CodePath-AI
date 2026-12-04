"""Python file discovery, repository inventory generation, and manifest persistence."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any
from uuid import uuid4

from pydantic import ValidationError

from app.core.config import Settings
from app.core.exceptions import (
    EmptyRepositoryError,
    InvalidRepositoryIdError,
    ManifestCorruptedError,
    NoPythonFilesError,
    RepositoryNotFoundError,
)
from app.core.logging import get_logger
from app.schemas.rag import RepositoryListItem, RepositoryListResponse
from app.schemas.repository import (
    PythonFileInfo,
    RepositoryInventoryResponse,
    RepositoryMetadata,
    RepositoryStatistics,
)
from app.services.github_service import (
    GitHubService,
    extract_zip_safely,
    parse_github_url,
)
from app.services.state_store_service import MongoStateStoreService

logger = get_logger(__name__)

EXCLUDED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "__pycache__",
        ".venv",
        "venv",
        "env",
        ".env",
        "node_modules",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        "dist",
        "build",
        ".eggs",
        ".hg",
        ".svn",
        ".idea",
        ".vscode",
    }
)

IGNORED_FILE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".pyc",
        ".pyo",
        ".pyd",
        ".so",
        ".dll",
        ".dylib",
        ".exe",
        ".bin",
        ".class",
        ".o",
        ".a",
    }
)

IGNORED_FILE_NAMES: frozenset[str] = frozenset(
    {
        ".DS_Store",
        "Thumbs.db",
        "desktop.ini",
    }
)

_REPO_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAMPLE_READ_BYTES = 1024


def _should_ignore_dir(dir_name: str) -> bool:
    return dir_name in EXCLUDED_DIRS or dir_name.endswith(".egg-info")


def _should_ignore_file(file_name: str) -> bool:
    if file_name in IGNORED_FILE_NAMES:
        return True
    suffix = Path(file_name).suffix.lower()
    return suffix in IGNORED_FILE_EXTENSIONS


def _is_readable_text_source(file_path: Path) -> bool:
    """Verify a Python source file can be opened and does not look like a binary blob."""
    try:
        with file_path.open("rb") as fh:
            sample = fh.read(_SAMPLE_READ_BYTES)
        if b"\x00" in sample:
            logger.warning("Skipping binary-like .py file: %s", file_path.name)
            return False
        return True
    except OSError as exc:
        logger.warning("Skipping unreadable file %s: %s", file_path.name, exc)
        return False


def _insert_into_tree(tree: dict[str, Any], rel_parts: tuple[str, ...], file_size: int) -> None:
    """Insert a discovered file into the nested directory structure dictionary."""
    node = tree
    for part in rel_parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[rel_parts[-1]] = {"type": "file", "size": file_size}


def _sort_tree(tree: dict[str, Any]) -> dict[str, Any]:
    """Recursively sort directory entries for deterministic output."""
    sorted_dict: dict[str, Any] = {}
    for key in sorted(tree.keys(), key=lambda k: (isinstance(tree[k], dict) and "type" in tree[k], k.lower())):
        value = tree[key]
        if isinstance(value, dict) and "type" not in value:
            sorted_dict[key] = _sort_tree(value)
        else:
            sorted_dict[key] = value
    return sorted_dict


def discover_repository_files(
    source_dir: Path,
) -> tuple[int, list[PythonFileInfo], dict[str, Any]]:
    """Recursively scan source_dir to inventory Python files and build the directory tree.

    Returns (total_files, python_files, directory_structure).
    """
    source_dir = source_dir.resolve()
    if not source_dir.exists() or not source_dir.is_dir():
        raise EmptyRepositoryError("Extracted repository directory does not exist.")

    total_files = 0
    python_files: list[PythonFileInfo] = []
    directory_tree: dict[str, Any] = {}

    for current_root, dir_names, file_names in os.walk(source_dir, topdown=True):
        # Prune ignored directories in-place so os.walk never descends into them.
        dir_names[:] = sorted(d for d in dir_names if not _should_ignore_dir(d))

        current_path = Path(current_root)
        for file_name in sorted(file_names):
            if _should_ignore_file(file_name):
                continue

            full_path = current_path / file_name
            if full_path.is_symlink():
                continue

            try:
                file_size = full_path.stat().st_size
            except OSError as exc:
                logger.warning("Skipping inaccessible file %s: %s", file_name, exc)
                continue

            rel_path = full_path.relative_to(source_dir)
            rel_posix = rel_path.as_posix()

            if file_name.endswith(".py"):
                if not _is_readable_text_source(full_path):
                    continue
                python_files.append(
                    PythonFileInfo(
                        path=rel_posix,
                        name=file_name,
                        size=file_size,
                    )
                )

            total_files += 1
            _insert_into_tree(directory_tree, rel_path.parts, file_size)

    if total_files == 0:
        raise EmptyRepositoryError("The repository contains no discoverable files.")

    if not python_files:
        raise NoPythonFilesError("The repository does not contain any Python (.py) files.")

    python_files.sort(key=lambda item: item.path)
    return total_files, python_files, _sort_tree(directory_tree)


def generate_repository_id(owner: str, name: str) -> str:
    """Create a collision-resistant, filesystem-safe repository identifier."""
    safe_owner = re.sub(r"[^a-z0-9_-]", "-", owner.lower()).strip("-") or "owner"
    safe_name = re.sub(r"[^a-z0-9_-]", "-", name.lower()).strip("-") or "repo"
    prefix = f"{safe_owner[:32]}-{safe_name[:32]}"
    return f"{prefix}-{uuid4().hex[:12]}"


def validate_repository_id(repository_id: str) -> str:
    """Validate that a repository identifier is safe for workspace lookup."""
    if (
        not repository_id
        or ".." in repository_id
        or "/" in repository_id
        or "\\" in repository_id
        or not _REPO_ID_PATTERN.match(repository_id)
    ):
        raise InvalidRepositoryIdError("Invalid repository identifier format.")
    return repository_id


class RepositoryInventoryService:
    """Orchestrates repository ingestion, file discovery, and manifest persistence."""

    MANIFEST_FILENAME = "manifest.json"
    SOURCE_DIRNAME = "source"
    ARCHIVE_FILENAME = "repository.zip"

    def __init__(
        self,
        settings: Settings,
        github_service: GitHubService | None = None,
        state_store: MongoStateStoreService | None = None,
    ) -> None:
        self._settings = settings
        self._github_service = github_service or GitHubService(settings)
        self._state_store = state_store or MongoStateStoreService(settings)

    def _get_workspace_dir(self, repository_id: str) -> Path:
        storage_dir = self._settings.get_storage_dir()
        workspace_dir = (storage_dir / repository_id).resolve()
        if not workspace_dir.is_relative_to(storage_dir):
            raise InvalidRepositoryIdError("Invalid repository workspace path.")
        return workspace_dir

    def ingest_repository(self, repository_url: str) -> RepositoryInventoryResponse:
        """Validate URL, retrieve GitHub repo, discover Python files, and persist inventory."""
        parsed_url = parse_github_url(repository_url)
        repo_metadata = self._github_service.fetch_repository_metadata(parsed_url)

        repository_id = generate_repository_id(repo_metadata.owner, repo_metadata.name)
        workspace_dir = self._get_workspace_dir(repository_id)
        source_dir = workspace_dir / self.SOURCE_DIRNAME
        archive_path = workspace_dir / self.ARCHIVE_FILENAME
        manifest_path = workspace_dir / self.MANIFEST_FILENAME

        workspace_dir.mkdir(parents=True, exist_ok=True)
        ingestion_succeeded = False

        try:
            self._github_service.download_repository_archive(repo_metadata, archive_path)
            extract_zip_safely(
                archive_path,
                source_dir,
                max_uncompressed_bytes=self._settings.max_repository_size_bytes,
                max_files=self._settings.MAX_EXTRACTED_FILES,
                strip_single_root=True,
            )

            # Remove temporary archive after successful extraction to save disk space.
            archive_path.unlink(missing_ok=True)

            total_files, python_files, directory_structure = discover_repository_files(source_dir)
            total_python_size = sum(item.size for item in python_files)

            inventory = RepositoryInventoryResponse(
                repository=RepositoryMetadata(
                    id=repository_id,
                    name=repo_metadata.name,
                    owner=repo_metadata.owner,
                    url=repo_metadata.canonical_url,
                    default_branch=repo_metadata.default_branch,
                    ingested_at=datetime.now(timezone.utc),
                    status="completed",
                ),
                statistics=RepositoryStatistics(
                    total_files=total_files,
                    python_files=len(python_files),
                    total_python_size_bytes=total_python_size,
                ),
                python_files=python_files,
                directory_structure=directory_structure,
                ingestion_status="completed",
            )

            manifest_path.write_text(
                inventory.model_dump_json(indent=2),
                encoding="utf-8",
            )
            self._state_store.save_manifest(inventory)
            ingestion_succeeded = True
            logger.info(
                "Ingested %s/%s as %s (%d Python files / %d total files)",
                repo_metadata.owner,
                repo_metadata.name,
                repository_id,
                len(python_files),
                total_files,
            )
            return inventory
        finally:
            if not ingestion_succeeded:
                shutil.rmtree(workspace_dir, ignore_errors=True)

    def get_repository_inventory(self, repository_id: str) -> RepositoryInventoryResponse:
        """Load a previously persisted repository inventory manifest from local storage."""
        validated_id = validate_repository_id(repository_id)
        workspace_dir = self._get_workspace_dir(validated_id)
        manifest_path = workspace_dir / self.MANIFEST_FILENAME

        if not workspace_dir.exists() or not manifest_path.is_file():
            restored = self._state_store.load_manifest(validated_id)
            if restored is not None:
                workspace_dir.mkdir(parents=True, exist_ok=True)
                manifest_path.write_text(restored.model_dump_json(indent=2), encoding="utf-8")
                return restored
            raise RepositoryNotFoundError(
                f"No ingested repository found for ID '{validated_id}'."
            )

        try:
            raw_manifest = manifest_path.read_text(encoding="utf-8")
            return RepositoryInventoryResponse.model_validate_json(raw_manifest)
        except (OSError, json.JSONDecodeError, ValidationError) as exc:
            logger.error("Corrupted manifest for repository ID %s: %s", validated_id, exc)
            raise ManifestCorruptedError(
                "Stored repository inventory manifest is unreadable or corrupted."
            ) from exc

    def list_repositories(self) -> RepositoryListResponse:
        """List all ingested repositories from MongoDB and local storage workspaces."""
        items_by_id: dict[str, RepositoryListItem] = {}
        storage_dir = self._settings.get_storage_dir()

        for row in self._state_store.list_repositories():
            rid = row.get("repository_id")
            if not rid:
                continue
            flags = self._state_store.get_artifact_flags(rid)
            ws = storage_dir / rid
            items_by_id[rid] = RepositoryListItem(
                repository_id=rid,
                repo_name=row.get("repo_name", ""),
                owner=row.get("owner", ""),
                github_url=row.get("github_url", ""),
                total_python_files=int(row.get("total_python_files", 0)),
                status=row.get("status", "completed"),
                created_at=row["created_at"],
                has_ast_analysis=flags["has_ast_analysis"] or (ws / "ast_analysis.json").is_file(),
                has_dependency_graph=flags["has_dependency_graph"] or (ws / "dependency_graph.json").is_file(),
                has_semantic_index=flags["has_semantic_index"] or (ws / "index_status.json").is_file(),
            )

        if storage_dir.exists():
            for child in storage_dir.iterdir():
                if not child.is_dir():
                    continue
                manifest_file = child / self.MANIFEST_FILENAME
                if not manifest_file.is_file():
                    continue
                try:
                    inv = RepositoryInventoryResponse.model_validate_json(
                        manifest_file.read_text(encoding="utf-8")
                    )
                except (OSError, json.JSONDecodeError, ValidationError):
                    continue
                rid = inv.repository.id
                if rid not in items_by_id:
                    items_by_id[rid] = RepositoryListItem(
                        repository_id=rid,
                        repo_name=inv.repository.name,
                        owner=inv.repository.owner,
                        github_url=inv.repository.url,
                        total_python_files=inv.statistics.python_files,
                        status=inv.ingestion_status,
                        created_at=inv.repository.ingested_at,
                        has_ast_analysis=(child / "ast_analysis.json").is_file(),
                        has_dependency_graph=(child / "dependency_graph.json").is_file(),
                        has_semantic_index=(child / "index_status.json").is_file(),
                    )

        sorted_items = sorted(
            items_by_id.values(),
            key=lambda item: item.created_at,
            reverse=True,
        )
        return RepositoryListResponse(repositories=sorted_items, total=len(sorted_items))

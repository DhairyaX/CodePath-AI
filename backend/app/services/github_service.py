"""GitHub URL validation, repository retrieval, and secure ZIP extraction."""

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re
import stat
from urllib.parse import urlparse
import zipfile

import httpx

from app.core.config import Settings
from app.core.exceptions import (
    ArchiveDownloadError,
    ArchiveSecurityError,
    EmptyRepositoryError,
    GitHubRateLimitError,
    InvalidArchiveError,
    InvalidRepositoryURLError,
    NetworkConnectionError,
    RepositoryAccessDeniedError,
    RepositoryNotFoundError,
    RepositoryTooLargeError,
    RequestTimeoutError,
)
from app.core.logging import get_logger

logger = get_logger(__name__)

_OWNER_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_REPO_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")
_DRIVE_LETTER_PATTERN = re.compile(r"^[A-Za-z]:")

_ALLOWED_GITHUB_HOSTS = frozenset(
    {
        "github.com",
        "api.github.com",
        "codeload.github.com",
        "objects.githubusercontent.com",
    }
)
_IGNORED_ARCHIVE_ENTRIES = frozenset({"pax_global_header"})
_MAX_REDIRECTS = 5
_CHUNK_SIZE = 65536


@dataclass(frozen=True)
class ParsedGitHubURL:
    """Validated GitHub repository coordinates."""

    owner: str
    name: str
    canonical_url: str


@dataclass(frozen=True)
class GitHubRepoMetadata:
    """Subset of GitHub repository metadata required for ingestion."""

    owner: str
    name: str
    canonical_url: str
    default_branch: str
    size_kb: int
    is_private: bool


def parse_github_url(raw_url: str) -> ParsedGitHubURL:
    """Validate and extract owner and repository name from a GitHub HTTPS URL.

    Only strict `https://github.com/<owner>/<repo>` URLs (with optional trailing
    slash and/or `.git` suffix) are accepted. Arbitrary hosts, extra path segments,
    query strings, fragments, and credentials in the URL are rejected.
    """
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise InvalidRepositoryURLError("Repository URL must be a non-empty string.")

    cleaned = raw_url.strip()
    if any(ch.isspace() for ch in cleaned):
        raise InvalidRepositoryURLError("Repository URL must not contain whitespace.")

    parsed = urlparse(cleaned)

    if parsed.scheme.lower() != "https":
        raise InvalidRepositoryURLError("Only HTTPS GitHub repository URLs are supported.")

    if parsed.username or parsed.password:
        raise InvalidRepositoryURLError("Repository URL must not include embedded credentials.")

    if parsed.netloc.lower() != "github.com":
        raise InvalidRepositoryURLError("Unsupported host. Only github.com repositories are allowed.")

    if parsed.query or parsed.fragment:
        raise InvalidRepositoryURLError("Repository URL must not contain query parameters or fragments.")

    path = parsed.path.strip("/")
    if not path:
        raise InvalidRepositoryURLError("Repository URL must include an owner and repository name.")

    segments = path.split("/")
    if len(segments) != 2:
        raise InvalidRepositoryURLError(
            "Invalid GitHub repository path. Expected format: https://github.com/<owner>/<repository>"
        )

    owner, repo = segments
    if repo.endswith(".git"):
        repo = repo[:-4]

    if not owner or not _OWNER_PATTERN.match(owner):
        raise InvalidRepositoryURLError("Invalid GitHub repository owner name.")

    if not repo or repo in {".", ".."} or repo.endswith(".git") or not _REPO_PATTERN.match(repo):
        raise InvalidRepositoryURLError("Invalid GitHub repository name.")

    canonical_url = f"https://github.com/{owner}/{repo}"
    return ParsedGitHubURL(owner=owner, name=repo, canonical_url=canonical_url)


def _is_rate_limit_response(response: httpx.Response) -> bool:
    """Determine whether a 403/429 GitHub response indicates API rate limiting."""
    if response.status_code == 429:
        return True
    remaining = response.headers.get("X-RateLimit-Remaining")
    if remaining == "0":
        return True
    try:
        payload = response.json()
        message = str(payload.get("message", "")).lower()
        return "rate limit" in message
    except ValueError:
        return "rate limit" in response.text.lower()


def _validate_archive_entry_path(raw_name: str) -> PurePosixPath | None:
    """Validate a single ZIP member path against Zip Slip and unsafe path patterns.

    Returns a sanitized PurePosixPath relative path, or None for ignored archive metadata.
    Raises ArchiveSecurityError on any suspicious path.
    """
    if "\x00" in raw_name:
        raise ArchiveSecurityError("Archive contains a path with null bytes.")

    normalized = raw_name.replace("\\", "/")
    if normalized.startswith("/") or _DRIVE_LETTER_PATTERN.match(normalized):
        raise ArchiveSecurityError("Archive contains an absolute or drive-qualified file path.")

    parts = [part for part in normalized.split("/") if part and part != "."]
    if not parts:
        return None

    if any(part == ".." for part in parts):
        raise ArchiveSecurityError("Archive contains unsafe path traversal sequences.")

    if len(parts) == 1 and parts[0] in _IGNORED_ARCHIVE_ENTRIES:
        return None

    return PurePosixPath(*parts)


def _is_symlink_zipinfo(info: zipfile.ZipInfo) -> bool:
    """Check whether a ZipInfo entry represents a POSIX symbolic link."""
    mode = (info.external_attr >> 16) & 0o170000
    return stat.S_ISLNK(mode)


def extract_zip_safely(
    zip_path: Path,
    destination_dir: Path,
    *,
    max_uncompressed_bytes: int,
    max_files: int,
    strip_single_root: bool = True,
) -> int:
    """Safely extract a ZIP archive into destination_dir with Zip Slip and size guards.

    Returns the number of extracted regular files.
    """
    destination_dir = destination_dir.resolve()
    destination_dir.mkdir(parents=True, exist_ok=True)

    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError) as exc:
        raise InvalidArchiveError("Downloaded repository archive is invalid or corrupted.") from exc

    with zf:
        entries = zf.infolist()
        if not entries:
            raise EmptyRepositoryError("Repository archive contains no files.")

        if len(entries) > max_files:
            raise RepositoryTooLargeError(
                f"Repository archive exceeds the maximum allowed entry count ({max_files})."
            )

        validated_entries: list[tuple[zipfile.ZipInfo, PurePosixPath]] = []
        top_level_names: set[str] = set()
        declared_total_size = 0

        for info in entries:
            if _is_symlink_zipinfo(info):
                logger.warning("Skipping symbolic link entry in archive: %s", info.filename)
                continue

            safe_rel = _validate_archive_entry_path(info.filename)
            if safe_rel is None:
                continue

            declared_total_size += max(info.file_size, 0)
            if declared_total_size > max_uncompressed_bytes:
                raise RepositoryTooLargeError(
                    "Repository uncompressed contents exceed the configured size limit."
                )

            top_level_names.add(safe_rel.parts[0])
            validated_entries.append((info, safe_rel))

        if not validated_entries:
            raise EmptyRepositoryError("Repository archive contains no extractable entries.")

        should_strip_root = (
            strip_single_root
            and len(top_level_names) == 1
            and any(len(rel.parts) > 1 or info.is_dir() for info, rel in validated_entries)
        )

        extracted_files = 0
        actual_total_bytes = 0

        for info, rel_path in validated_entries:
            effective_rel = PurePosixPath(*rel_path.parts[1:]) if should_strip_root else rel_path
            if not effective_rel.parts:
                continue

            target_path = (destination_dir / Path(*effective_rel.parts)).resolve()
            if not target_path.is_relative_to(destination_dir):
                raise ArchiveSecurityError("Archive extraction attempted to write outside workspace.")

            if info.is_dir():
                target_path.mkdir(parents=True, exist_ok=True)
                continue

            target_path.parent.mkdir(parents=True, exist_ok=True)

            try:
                with zf.open(info, "r") as src, target_path.open("wb") as dst:
                    while True:
                        chunk = src.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        actual_total_bytes += len(chunk)
                        if actual_total_bytes > max_uncompressed_bytes:
                            raise RepositoryTooLargeError(
                                "Repository uncompressed contents exceed the configured size limit."
                            )
                        dst.write(chunk)
            except (zipfile.BadZipFile, RuntimeError, EOFError) as exc:
                raise InvalidArchiveError("Failed to read entries from repository archive.") from exc

            extracted_files += 1

        if extracted_files == 0:
            raise EmptyRepositoryError("Repository archive contains no source files.")

        return extracted_files


class GitHubService:
    """Service responsible for interacting with the GitHub REST API and downloading archives."""

    def __init__(self, settings: Settings, http_client: httpx.Client | None = None) -> None:
        self._settings = settings
        self._external_client = http_client

    def _build_headers(self, *, include_auth: bool = True) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": f"{self._settings.APP_NAME}/{self._settings.APP_VERSION}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if include_auth and self._settings.GITHUB_TOKEN is not None:
            token = self._settings.GITHUB_TOKEN.get_secret_value().strip()
            if token:
                headers["Authorization"] = f"Bearer {token}"
        return headers

    def _create_client(self) -> httpx.Client:
        return httpx.Client(
            timeout=httpx.Timeout(self._settings.REQUEST_TIMEOUT),
            follow_redirects=False,
        )

    def fetch_repository_metadata(self, parsed_url: ParsedGitHubURL) -> GitHubRepoMetadata:
        """Fetch repository metadata from the GitHub REST API."""
        api_base = self._settings.GITHUB_API_BASE_URL.rstrip("/")
        metadata_url = f"{api_base}/repos/{parsed_url.owner}/{parsed_url.name}"
        headers = self._build_headers(include_auth=True)

        logger.info("Fetching GitHub metadata for %s/%s", parsed_url.owner, parsed_url.name)

        client = self._external_client or self._create_client()
        should_close = self._external_client is None
        try:
            try:
                response = client.get(metadata_url, headers=headers)
            except httpx.TimeoutException as exc:
                raise RequestTimeoutError("Timed out while contacting GitHub API.") from exc
            except httpx.RequestError as exc:
                raise NetworkConnectionError("Unable to connect to GitHub API.") from exc

            if response.status_code == 404:
                raise RepositoryNotFoundError(
                    "Repository not found on GitHub or it is private."
                )
            if response.status_code == 401:
                raise RepositoryAccessDeniedError(
                    "Authentication failed or repository access is denied."
                )
            if response.status_code in (403, 429):
                if _is_rate_limit_response(response):
                    raise GitHubRateLimitError(
                        "GitHub API rate limit exceeded. Configure GITHUB_TOKEN or retry later."
                    )
                raise RepositoryAccessDeniedError(
                    "Access to the GitHub repository is forbidden or the repository is private."
                )
            if response.status_code != 200:
                raise ArchiveDownloadError(
                    f"GitHub API returned unexpected HTTP status {response.status_code}."
                )

            try:
                payload = response.json()
            except ValueError as exc:
                raise ArchiveDownloadError("GitHub API returned invalid JSON metadata.") from exc

            if payload.get("private") is True:
                raise RepositoryAccessDeniedError("Private GitHub repositories are not accessible.")

            default_branch = payload.get("default_branch")
            if not isinstance(default_branch, str) or not default_branch.strip():
                raise ArchiveDownloadError("Repository does not specify a default branch.")

            size_kb = payload.get("size", 0)
            if not isinstance(size_kb, int):
                size_kb = 0

            if size_kb * 1024 > self._settings.max_repository_size_bytes:
                raise RepositoryTooLargeError(
                    f"Repository size exceeds the maximum limit of {self._settings.MAX_REPOSITORY_SIZE_MB} MB."
                )

            return GitHubRepoMetadata(
                owner=parsed_url.owner,
                name=parsed_url.name,
                canonical_url=parsed_url.canonical_url,
                default_branch=default_branch.strip(),
                size_kb=size_kb,
                is_private=False,
            )
        finally:
            if should_close:
                client.close()

    def _validate_redirect_url(self, location: str, base_url: str) -> str:
        """Resolve and validate that any redirect stays strictly within trusted GitHub hosts."""
        resolved = str(httpx.URL(base_url).join(location))
        parsed = urlparse(resolved)
        host = (parsed.hostname or "").lower()
        if parsed.scheme.lower() != "https" or host not in _ALLOWED_GITHUB_HOSTS:
            raise ArchiveSecurityError(
                "Archive download redirected to an untrusted external host."
            )
        return resolved

    def download_repository_archive(
        self,
        metadata: GitHubRepoMetadata,
        archive_path: Path,
    ) -> int:
        """Download the repository ZIP archive for its default branch with size and redirect guards."""
        api_base = self._settings.GITHUB_API_BASE_URL.rstrip("/")
        current_url = (
            f"{api_base}/repos/{metadata.owner}/{metadata.name}/zipball/{metadata.default_branch}"
        )
        max_bytes = self._settings.max_repository_size_bytes

        logger.info(
            "Downloading repository archive for %s/%s (branch=%s)",
            metadata.owner,
            metadata.name,
            metadata.default_branch,
        )

        client = self._external_client or self._create_client()
        should_close = self._external_client is None
        try:
            for hop in range(_MAX_REDIRECTS + 1):
                parsed_current = urlparse(current_url)
                include_auth = (parsed_current.hostname or "").lower() == "api.github.com"
                headers = self._build_headers(include_auth=include_auth)

                try:
                    with client.stream("GET", current_url, headers=headers) as response:
                        if response.status_code in (301, 302, 303, 307, 308):
                            location = response.headers.get("Location")
                            if not location:
                                raise ArchiveDownloadError(
                                    "GitHub archive redirect response was missing a Location header."
                                )
                            if hop >= _MAX_REDIRECTS:
                                raise ArchiveDownloadError(
                                    "Too many redirects while downloading repository archive."
                                )
                            current_url = self._validate_redirect_url(location, current_url)
                            continue

                        if response.status_code == 404:
                            if metadata.size_kb == 0:
                                raise EmptyRepositoryError(
                                    "Repository appears to be empty and has no downloadable archive."
                                )
                            raise ArchiveDownloadError(
                                "Repository ZIP archive could not be found on GitHub."
                            )
                        if response.status_code == 401:
                            raise RepositoryAccessDeniedError(
                                "Authentication failed while downloading repository archive."
                            )
                        if response.status_code in (403, 429):
                            if _is_rate_limit_response(response):
                                raise GitHubRateLimitError(
                                    "GitHub API rate limit exceeded while downloading archive."
                                )
                            raise RepositoryAccessDeniedError(
                                "Access denied while downloading repository archive."
                            )
                        if response.status_code != 200:
                            raise ArchiveDownloadError(
                                f"Failed to download repository archive (HTTP {response.status_code})."
                            )

                        content_length = response.headers.get("Content-Length")
                        if content_length is not None:
                            try:
                                if int(content_length) > max_bytes:
                                    raise RepositoryTooLargeError(
                                        f"Repository archive exceeds the maximum limit of {self._settings.MAX_REPOSITORY_SIZE_MB} MB."
                                    )
                            except ValueError:
                                pass

                        downloaded_bytes = 0
                        archive_path.parent.mkdir(parents=True, exist_ok=True)
                        with archive_path.open("wb") as out_file:
                            for chunk in response.iter_bytes(chunk_size=_CHUNK_SIZE):
                                if not chunk:
                                    continue
                                downloaded_bytes += len(chunk)
                                if downloaded_bytes > max_bytes:
                                    raise RepositoryTooLargeError(
                                        f"Repository archive exceeds the maximum limit of {self._settings.MAX_REPOSITORY_SIZE_MB} MB."
                                    )
                                out_file.write(chunk)

                        if downloaded_bytes == 0:
                            raise EmptyRepositoryError("Downloaded repository archive is empty.")

                        return downloaded_bytes
                except httpx.TimeoutException as exc:
                    raise RequestTimeoutError("Timed out while downloading repository archive.") from exc
                except httpx.RequestError as exc:
                    raise NetworkConnectionError(
                        "Network error occurred while downloading repository archive."
                    ) from exc

            raise ArchiveDownloadError("Failed to resolve repository archive download.")
        finally:
            if should_close:
                client.close()

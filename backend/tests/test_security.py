"""Security tests for ZIP extraction, Zip Slip, size limits, and redirect guards."""

from pathlib import Path
import zipfile

import httpx
import pytest

from app.core.config import Settings
from app.core.exceptions import (
    ArchiveSecurityError,
    InvalidArchiveError,
    RepositoryTooLargeError,
)
from app.services.github_service import (
    GitHubService,
    _validate_archive_entry_path,
    extract_zip_safely,
    parse_github_url,
)
from tests.conftest import build_zip_bytes


@pytest.mark.parametrize(
    "malicious_entry",
    [
        "../../evil.py",
        "repo-main/../../outside.py",
        "/etc/passwd",
        "\\Windows\\System32\\bad.py",
        "C:\\evil.py",
    ],
)
def test_zip_slip_paths_rejected(tmp_path: Path, malicious_entry: str) -> None:
    zip_path = tmp_path / "malicious.zip"
    zip_path.write_bytes(build_zip_bytes({malicious_entry: "print('pwned')"}))

    with pytest.raises(ArchiveSecurityError):
        extract_zip_safely(
            zip_path,
            tmp_path / "extracted",
            max_uncompressed_bytes=1024 * 1024,
            max_files=100,
        )


def test_archive_entry_with_null_byte_rejected() -> None:
    with pytest.raises(ArchiveSecurityError):
        _validate_archive_entry_path("repo-main/bad\x00name.py")


def test_zip_symlink_is_skipped_and_never_created(tmp_path: Path) -> None:
    zip_path = tmp_path / "symlink.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        link_info = zipfile.ZipInfo("repo-main/link.py")
        # POSIX symlink mode 0o120777
        link_info.external_attr = 0o120777 << 16
        zf.writestr(link_info, "/etc/passwd")
        zf.writestr("repo-main/app.py", "print('safe')\n")

    dest = tmp_path / "extracted"
    extracted_count = extract_zip_safely(
        zip_path,
        dest,
        max_uncompressed_bytes=1024 * 1024,
        max_files=100,
    )

    assert extracted_count == 1
    assert (dest / "app.py").is_file()
    assert not (dest / "link.py").exists()
    assert not (dest / "link.py").is_symlink()


def test_invalid_zip_archive_rejected(tmp_path: Path) -> None:
    corrupt_zip = tmp_path / "corrupt.zip"
    corrupt_zip.write_bytes(b"NOT A VALID ZIP ARCHIVE")

    with pytest.raises(InvalidArchiveError):
        extract_zip_safely(
            corrupt_zip,
            tmp_path / "extracted",
            max_uncompressed_bytes=1024 * 1024,
            max_files=100,
        )


def test_uncompressed_size_limit_enforced_during_extraction(tmp_path: Path) -> None:
    zip_path = tmp_path / "large.zip"
    zip_path.write_bytes(build_zip_bytes({"repo-main/big.py": "a" * 2048}))

    with pytest.raises(RepositoryTooLargeError):
        extract_zip_safely(
            zip_path,
            tmp_path / "extracted",
            max_uncompressed_bytes=1024,
            max_files=100,
        )


def test_metadata_size_limit_enforced(test_settings: Settings) -> None:
    small_limit_settings = Settings(
        REPOSITORY_STORAGE_PATH=test_settings.REPOSITORY_STORAGE_PATH,
        MAX_REPOSITORY_SIZE_MB=1,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        # GitHub size field is in KB: 2048 KB = 2 MB > 1 MB limit
        return httpx.Response(200, json={"default_branch": "main", "private": False, "size": 2048})

    service = GitHubService(
        settings=small_limit_settings,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(RepositoryTooLargeError):
        service.fetch_repository_metadata(parse_github_url("https://github.com/psf/huge"))


def test_streaming_download_size_limit_enforced(tmp_path: Path, test_settings: Settings) -> None:
    small_limit_settings = Settings(
        REPOSITORY_STORAGE_PATH=test_settings.REPOSITORY_STORAGE_PATH,
        MAX_REPOSITORY_SIZE_MB=1,
    )
    oversized_payload = b"x" * (1024 * 1024 + 10)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/psf/big":
            return httpx.Response(200, json={"default_branch": "main", "private": False, "size": 100})
        return httpx.Response(200, content=oversized_payload)

    service = GitHubService(
        settings=small_limit_settings,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    meta = service.fetch_repository_metadata(parse_github_url("https://github.com/psf/big"))
    with pytest.raises(RepositoryTooLargeError):
        service.download_repository_archive(meta, tmp_path / "big.zip")


def test_untrusted_redirect_host_rejected(tmp_path: Path, test_settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/psf/requests":
            return httpx.Response(200, json={"default_branch": "main", "private": False, "size": 10})
        return httpx.Response(302, headers={"Location": "https://evil.example.com/payload.zip"})

    service = GitHubService(
        settings=test_settings,
        http_client=httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False),
    )
    meta = service.fetch_repository_metadata(parse_github_url("https://github.com/psf/requests"))
    with pytest.raises(ArchiveSecurityError):
        service.download_repository_archive(meta, tmp_path / "repo.zip")

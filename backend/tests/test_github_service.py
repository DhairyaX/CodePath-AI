"""Tests for GitHub metadata retrieval and archive download handling."""

from pathlib import Path

import httpx
import pytest

from app.core.config import Settings
from app.core.exceptions import (
    ArchiveDownloadError,
    EmptyRepositoryError,
    GitHubRateLimitError,
    NetworkConnectionError,
    RepositoryAccessDeniedError,
    RepositoryNotFoundError,
    RequestTimeoutError,
)
from app.services.github_service import GitHubService, parse_github_url
from tests.conftest import build_zip_bytes


def test_fetch_metadata_and_download_archive_with_redirect(tmp_path: Path, test_settings: Settings) -> None:
    sample_zip = build_zip_bytes(
        {
            "psf-requests-abc123/": b"",
            "psf-requests-abc123/README.md": "# Requests",
            "psf-requests-abc123/src/requests/api.py": "def get(url):\n    return url\n",
        }
    )
    seen_auth_headers: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_auth_headers[request.url.host] = request.headers.get("Authorization")
        if request.url.path == "/repos/psf/requests":
            return httpx.Response(
                200,
                json={"default_branch": "main", "private": False, "size": 128},
            )
        if request.url.path == "/repos/psf/requests/zipball/main":
            return httpx.Response(
                302,
                headers={"Location": "https://codeload.github.com/psf/requests/legacy.zip/main"},
            )
        if request.url.host == "codeload.github.com":
            return httpx.Response(
                200,
                content=sample_zip,
                headers={"Content-Length": str(len(sample_zip))},
            )
        return httpx.Response(404)

    settings_with_token = Settings(
        REPOSITORY_STORAGE_PATH=test_settings.REPOSITORY_STORAGE_PATH,
        GITHUB_TOKEN="ghp_test_secret_token",
    )
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    service = GitHubService(settings=settings_with_token, http_client=client)

    parsed = parse_github_url("https://github.com/psf/requests")
    meta = service.fetch_repository_metadata(parsed)

    assert meta.owner == "psf"
    assert meta.name == "requests"
    assert meta.default_branch == "main"
    assert meta.size_kb == 128

    archive_path = tmp_path / "repo.zip"
    downloaded_bytes = service.download_repository_archive(meta, archive_path)
    assert downloaded_bytes == len(sample_zip)
    assert archive_path.read_bytes() == sample_zip
    # Token sent to api.github.com, stripped on redirect to codeload.github.com
    assert seen_auth_headers["api.github.com"] == "Bearer ghp_test_secret_token"
    assert seen_auth_headers["codeload.github.com"] is None


def test_github_not_found_error(test_settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "Not Found"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    service = GitHubService(settings=test_settings, http_client=client)

    with pytest.raises(RepositoryNotFoundError):
        service.fetch_repository_metadata(parse_github_url("https://github.com/psf/missing-repo"))


def test_github_private_repo_rejected(test_settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"default_branch": "main", "private": True, "size": 10})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    service = GitHubService(settings=test_settings, http_client=client)

    with pytest.raises(RepositoryAccessDeniedError):
        service.fetch_repository_metadata(parse_github_url("https://github.com/org/private-repo"))


def test_github_rate_limit_403_and_429(test_settings: Settings) -> None:
    def handler_403(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            headers={"X-RateLimit-Remaining": "0"},
            json={"message": "API rate limit exceeded"},
        )

    service_403 = GitHubService(
        settings=test_settings,
        http_client=httpx.Client(transport=httpx.MockTransport(handler_403)),
    )
    with pytest.raises(GitHubRateLimitError):
        service_403.fetch_repository_metadata(parse_github_url("https://github.com/psf/requests"))

    def handler_429(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"message": "Too many requests"})

    service_429 = GitHubService(
        settings=test_settings,
        http_client=httpx.Client(transport=httpx.MockTransport(handler_429)),
    )
    with pytest.raises(GitHubRateLimitError):
        service_429.fetch_repository_metadata(parse_github_url("https://github.com/psf/requests"))


def test_github_missing_default_branch(test_settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"private": False, "size": 10})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    service = GitHubService(settings=test_settings, http_client=client)

    with pytest.raises(ArchiveDownloadError):
        service.fetch_repository_metadata(parse_github_url("https://github.com/psf/requests"))


def test_github_network_failure_and_timeout(test_settings: Settings) -> None:
    def connect_error_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("DNS lookup failed", request=request)

    service_net = GitHubService(
        settings=test_settings,
        http_client=httpx.Client(transport=httpx.MockTransport(connect_error_handler)),
    )
    with pytest.raises(NetworkConnectionError):
        service_net.fetch_repository_metadata(parse_github_url("https://github.com/psf/requests"))

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Timed out", request=request)

    service_timeout = GitHubService(
        settings=test_settings,
        http_client=httpx.Client(transport=httpx.MockTransport(timeout_handler)),
    )
    with pytest.raises(RequestTimeoutError):
        service_timeout.fetch_repository_metadata(parse_github_url("https://github.com/psf/requests"))


def test_empty_github_repo_archive_404(tmp_path: Path, test_settings: Settings) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/owner/empty":
            return httpx.Response(200, json={"default_branch": "main", "private": False, "size": 0})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    service = GitHubService(settings=test_settings, http_client=client)
    meta = service.fetch_repository_metadata(parse_github_url("https://github.com/owner/empty"))

    with pytest.raises(EmptyRepositoryError):
        service.download_repository_archive(meta, tmp_path / "empty.zip")

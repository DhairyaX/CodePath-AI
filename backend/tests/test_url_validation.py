"""Tests for strict GitHub repository URL validation."""

import pytest

from app.core.exceptions import InvalidRepositoryURLError
from app.services.github_service import parse_github_url


@pytest.mark.parametrize(
    ("raw_url", "expected_owner", "expected_name", "expected_canonical"),
    [
        ("https://github.com/psf/requests", "psf", "requests", "https://github.com/psf/requests"),
        ("https://github.com/psf/requests/", "psf", "requests", "https://github.com/psf/requests"),
        ("https://github.com/psf/requests.git", "psf", "requests", "https://github.com/psf/requests"),
        ("https://github.com/psf/requests.git/", "psf", "requests", "https://github.com/psf/requests"),
        ("  https://github.com/tiangolo/fastapi  ", "tiangolo", "fastapi", "https://github.com/tiangolo/fastapi"),
        ("https://github.com/my-org/my_repo.py", "my-org", "my_repo.py", "https://github.com/my-org/my_repo.py"),
    ],
)
def test_valid_github_urls(
    raw_url: str,
    expected_owner: str,
    expected_name: str,
    expected_canonical: str,
) -> None:
    parsed = parse_github_url(raw_url)
    assert parsed.owner == expected_owner
    assert parsed.name == expected_name
    assert parsed.canonical_url == expected_canonical


@pytest.mark.parametrize(
    "invalid_url",
    [
        "",
        "   ",
        "not-a-url",
        "http://github.com/psf/requests",
        "ftp://github.com/psf/requests",
        "git@github.com:psf/requests.git",
        "https://gitlab.com/psf/requests",
        "https://bitbucket.org/psf/requests",
        "https://evil.com/github.com/psf/requests",
        "https://github.com:8443/psf/requests",
        "https://user:pass@github.com/psf/requests",
        "https://github.com/",
        "https://github.com/psf",
        "https://github.com/psf/requests/tree/main",
        "https://github.com/psf/requests/issues",
        "https://github.com/psf/requests?tab=readme",
        "https://github.com/psf/requests#installation",
        "https://github.com/psf/..",
        "https://github.com/psf/.",
        "https://github.com/-invalid/repo",
        "https://github.com/psf/requests.git.git",
        "https://github.com/psf/requests extra",
    ],
)
def test_invalid_github_urls_rejected(invalid_url: str) -> None:
    with pytest.raises(InvalidRepositoryURLError):
        parse_github_url(invalid_url)

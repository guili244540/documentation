"""GitHub API plumbing for the QA records worker: config, HTTP client, error mapping.

Also holds the storage port (``QaRecordsStore``) the activities use to read and
write the QA records workbook, and its single implementation today,
``GitHubQaRecordsStore`` (GitHub Contents API, blob sha as the version). A future
backend (R2, local file) implements the same port and is selected in
``_qa_records_store``.
"""

from __future__ import annotations

import os
from datetime import timedelta
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Protocol

import mistralai.workflows as workflows
from pydantic import BaseModel

if TYPE_CHECKING:
    import httpx


def _github_config() -> dict[str, object]:
    """Read the worker's GitHub configuration from the environment.

    The token only goes to ``GITHUB_API_BASE_URL``, which must be https.
    """

    def env_int(name: str, default: int) -> int:
        try:
            return int(os.environ.get(name, default))
        except (TypeError, ValueError):
            raise workflows.WorkflowError(f"{name.lower()}_not_an_integer", non_retryable=True) from None

    base_url = os.environ.get("GITHUB_API_BASE_URL", "https://api.github.com")
    if not base_url.startswith("https://"):
        raise workflows.WorkflowError(
            "github_api_base_url_not_https", non_retryable=True
        )
    token = os.environ.get("GITHUB_TOKEN", "")
    if not token:
        raise workflows.WorkflowError("github_token_not_configured", non_retryable=True)
    return {
        "base_url": base_url,
        "token": token,
        "owner": os.environ.get("GITHUB_LOG_OWNER", "guili244540"),
        "repo": os.environ.get("GITHUB_LOG_REPO", "documentation"),
        "path": os.environ.get("GITHUB_LOG_PATH", "Response Repository Matrix.xlsx"),
        "branch": os.environ.get("GITHUB_LOG_BRANCH", "main"),
        "sheet": os.environ.get("GITHUB_LOG_SHEET", "Test Log"),
        "lists_sheet": os.environ.get("GITHUB_LOG_LISTS_SHEET", "Lists"),
        "header_row": env_int("GITHUB_LOG_HEADER_ROW", 4),
        "last_row": env_int("GITHUB_LOG_LAST_ROW", 204),
    }


def _github_async_client(cfg: dict[str, object]) -> "httpx.AsyncClient":
    """Build the HTTP client for the GitHub API. Tests monkeypatch this seam."""
    import httpx

    return httpx.AsyncClient(
        base_url=cfg["base_url"], timeout=15, follow_redirects=False
    )


def _retry_after(response: "httpx.Response") -> timedelta | None:
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        delay = timedelta(seconds=int(value))
    except (ValueError, OverflowError):
        try:
            from datetime import UTC, datetime

            delay = parsedate_to_datetime(value) - datetime.now(UTC)
        except (TypeError, ValueError):
            return None
    return max(delay, timedelta(0))


def _require_ok(response: "httpx.Response", *ok: int) -> None:
    if response.status_code in ok:
        return
    if response.status_code == 401:
        raise workflows.WorkflowError(
            "github_token_invalid_or_expired", non_retryable=True
        )
    if response.status_code == 403:
        raise workflows.WorkflowError(
            "github_forbidden_check_token_scopes", non_retryable=True
        )
    if response.status_code == 404:
        raise workflows.WorkflowError("github_log_file_not_found", non_retryable=True)
    if response.status_code == 409:
        raise workflows.WorkflowError(
            "github_write_conflict_file_changed_since_read", non_retryable=True
        )
    retryable = response.status_code in {429, 502, 503, 504}
    raise workflows.WorkflowError(
        f"github_http_{response.status_code}",
        non_retryable=not retryable,
        next_retry_delay=_retry_after(response) if retryable else None,
    )


def _contents_url(cfg: dict[str, object]) -> str:
    return f"/repos/{cfg['owner']}/{cfg['repo']}/contents/{cfg['path']}"


def _auth_headers(cfg: dict[str, object]) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {cfg['token']}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


async def _get_contents(cfg: dict[str, object]) -> "httpx.Response":
    """GET the workbook file from GitHub; maps network errors, then checks the status."""
    import httpx

    try:
        async with _github_async_client(cfg) as client:
            response = await client.get(
                _contents_url(cfg),
                params={"ref": cfg["branch"]},
                headers=_auth_headers(cfg),
            )
    except httpx.RequestError:
        raise workflows.WorkflowError("github_api_unavailable") from None
    _require_ok(response, 200)
    return response


class StoreWriteResult(BaseModel):
    """Outcome of a compare-and-swap write through the storage port."""

    commit_sha: str
    commit_url: str
    file_url: str
    new_version: str


class QaRecordsStore(Protocol):
    """Storage port for the QA records workbook: content plus an opaque version.

    ``write`` is compare-and-swap on ``version``: a stale version must raise
    the same conflict error the GitHub 409 maps to, so a retried commit fails
    honestly instead of overwriting a concurrent write. The version string is
    opaque to callers; only the implementation interprets it.
    """

    async def read(self) -> tuple[str, str]:
        """Return ``(content_b64, version)`` for the current workbook."""
        ...

    async def write(
        self, content_b64: str, version: str, message: str
    ) -> StoreWriteResult:
        """Replace the workbook when ``version`` is still current."""
        ...


class GitHubQaRecordsStore:
    """``QaRecordsStore`` backed by the GitHub Contents API; the blob sha is the version."""

    def __init__(self, cfg: dict[str, object]) -> None:
        self._cfg = cfg

    async def read(self) -> tuple[str, str]:
        response = await _get_contents(self._cfg)
        try:
            body = response.json()
            content_b64: str = body["content"]
            blob_sha: str = body["sha"]
            if body.get("encoding") != "base64":
                raise ValueError("not base64")
        except (ValueError, KeyError, TypeError):
            raise workflows.WorkflowError(
                "github_log_file_too_large_or_unexpected_response", non_retryable=True
            ) from None
        return content_b64, blob_sha

    async def write(
        self, content_b64: str, version: str, message: str
    ) -> StoreWriteResult:
        import httpx

        cfg = self._cfg
        try:
            async with _github_async_client(cfg) as client:
                response = await client.put(
                    _contents_url(cfg),
                    json={
                        "message": message,
                        "content": content_b64,
                        "sha": version,
                        "branch": cfg["branch"],
                    },
                    headers=_auth_headers(cfg),
                )
        except httpx.RequestError:
            raise workflows.WorkflowError("github_api_unavailable") from None
        _require_ok(response, 200, 201)
        try:
            body = response.json()
            return StoreWriteResult(
                commit_sha=body["commit"]["sha"],
                commit_url=body["commit"]["html_url"],
                file_url=body["content"]["html_url"],
                new_version=body["content"]["sha"],
            )
        except (ValueError, KeyError, TypeError):
            raise workflows.WorkflowError(
                "github_unexpected_response", non_retryable=True
            ) from None


def _qa_records_store() -> QaRecordsStore:
    """The storage port implementation for the QA records workbook.

    Tests monkeypatch this seam. GitHub is the only implementation today; a
    future backend (R2, local file) implements ``QaRecordsStore`` and is
    selected here.
    """
    return GitHubQaRecordsStore(_github_config())

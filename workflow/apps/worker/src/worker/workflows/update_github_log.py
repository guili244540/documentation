"""Append a test entry to (or update an existing entry of) ``Response Repository Matrix.xlsx`` in the ``guili244540/documentation`` GitHub repository.

The GitHub connection follows Scenario 2 of the External API Integration guide (fixed
service credential): the deployment binds the workspace secret ``githubtoken`` as
``GITHUB_TOKEN``, and every GitHub call happens inside an activity, so the token never
crosses the workflow boundary. The repo, path and branch are worker configuration read
from the environment, not workflow input.

The workbook has several sheets; only the configured log sheet (``Test Log``) receives
new rows. The header row is located by configuration (``GITHUB_LOG_HEADER_ROW``) and the
columns are matched **by header name**, so extra columns do not break the append. The
``Lists`` sheet drives two things: allowed values for the categorical columns, and the
rebuild of the sheet dropdowns (openpyxl cannot round-trip the extension-based data
validations Excel stores, so they are recreated as standard validations on save).

Run shape (deterministic workflow, side effects in activities)::

    read_testlog        GET the workbook (bytes + blob sha + existing test IDs)
    [dry-run gate]      return the planned row without writing
    commit_testlog      edit the workbook with openpyxl (append a new row, or
                        update an existing Test ID row in place when
                        ``update_existing`` is set), PUT it with the blob sha
    verify_testlog      GET the file back and confirm the row landed
"""

from __future__ import annotations

import os
import time
from datetime import timedelta

import mistralai.workflows as workflows
from pydantic import BaseModel, ConfigDict, Field

from worker.workflows.github_log_client import (
    _auth_headers,
    _contents_url,
    _github_async_client,
    _github_config,
    _require_ok,
)
from worker.workflows.testlog_workbook import (
    EXPECTED_HEADERS,
    _last_data_row,
    _lists_values,
    _normalise_entry,
    _rebuild_data_validations,
    _require_headers,
)

GITHUB_API_RATE_LIMIT = workflows.RateLimit(
    time_window_in_sec=1, max_execution=30, key="github-api"
)

#: Media type of the log workbook, sent as the Files API upload's content type.
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

#: Signed-URL lifetime in hours: the shortest the Files API accepts (valid range 1-168 h).
#: The retention purge (PURGE_MAX_AGE) bounds the effective link lifetime to <= 35 min anyway.
SIGNED_URL_EXPIRY_HOURS = 1

#: Files API uploads older than this are deleted by the ``purge-testlog-files`` cron (R8/C11).
PURGE_MAX_AGE = timedelta(minutes=30)


class NewTestEntry(BaseModel):
    """One row to append to the log.

    ``question`` and ``quality`` are required; every other column is optional and
    left empty when omitted. Categorical fields are checked against the allowed
    values of the workbook's ``Lists`` sheet during the commit.
    """

    model_config = ConfigDict(hide_input_in_errors=True)
    question: str = Field(min_length=1, max_length=2000, description="Question received")
    quality: int = Field(ge=1, le=5, description="Quality rating of the original answer")
    service_team: str | None = Field(default=None, max_length=200)
    prompt_used: str | None = Field(default=None, max_length=10000, description="Original prompt")
    mistral_answer: str | None = Field(default=None, max_length=10000, description="Original Mistral answer")
    error_category: str | None = Field(default=None, max_length=200)
    correction_level: str | None = Field(default=None, max_length=200)
    human_edited_answer: str | None = Field(default=None, max_length=10000)
    outcome: str | None = Field(default=None, max_length=200)
    validated_for_reuse: bool | None = Field(default=None)
    prompt_review_count: int | None = Field(
        default=None, ge=1, le=999, description="Prompts needed to obtain the final result"
    )
    test_id: int | None = Field(
        default=None, ge=1, description="Explicit Test ID; next free ID when omitted"
    )


class UpdateGitHubLogInput(BaseModel):
    """Input of the ``update-github-log`` workflow.

    With ``update_existing`` the workflow updates the row of the explicit
    ``entry.test_id`` in place instead of appending a new row; fields left
    ``None`` keep the values already stored in that row.
    """

    entry: NewTestEntry
    commit_message: str | None = Field(default=None, max_length=500)
    dry_run: bool = Field(
        default=False, description="Plan the change without committing anything"
    )
    update_existing: bool = Field(
        default=False,
        description="Update the existing Test ID row in place instead of appending",
    )


class UpdateGitHubLogOutput(BaseModel):
    dry_run: bool
    test_id: int
    message: str
    commit_sha: str | None = None
    commit_url: str | None = None
    file_url: str | None = None
    verified: bool | None = None
    file_id: str = ""
    signed_url: str = ""


class ReadTestLogInput(BaseModel):
    """``read_testlog`` takes no business input; its configuration is worker env."""


class SheetState(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    base64_content: str
    blob_sha: str
    next_test_id: int
    existing_test_ids: list[int]
    headers: list[str]
    file_name: str
    file_id: str = ""
    signed_url: str = ""


class CommitTestLogInput(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    base64_content: str
    blob_sha: str
    entry: NewTestEntry
    test_id: int = Field(ge=1)
    commit_message: str
    update_existing: bool = False


class CommitResult(BaseModel):
    commit_sha: str
    commit_url: str
    file_url: str
    new_blob_sha: str


class VerifyTestLogInput(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    expected_blob_sha: str
    test_id: int
    question: str


class VerifyResult(BaseModel):
    verified: bool
    detail: str
    file_id: str = ""
    signed_url: str = ""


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


class PublishTestLogFileInput(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    base64_content: str
    file_name: str


class PublishedFile(BaseModel):
    """What ``publish-testlog-file`` returns: the Files API reference and its signed URL."""

    file_id: str = ""
    signed_url: str = ""


#: file_id -> upload time (epoch seconds): the process-local registry the purge cron deletes from.
_published_registry: dict[str, float] = {}


def _now() -> float:
    return time.time()


async def _refresh_signed_url(client: object, published: PublishedFile, logger) -> PublishedFile:
    """Re-mint the signed URL so every returned link has the full TTL (keeps the old one on failure)."""
    try:
        signed = await client.files.get_signed_url_async(
            file_id=published.file_id, expiry=SIGNED_URL_EXPIRY_HOURS
        )
        published.signed_url = str(signed.url)
    except Exception as error:
        logger.warning(
            "publish_testlog_file: signed url minting failed",
            file_id=published.file_id,
            error=type(error).__name__,
            status=getattr(error, "status_code", None),
        )
    return published


def _files_client() -> object:
    """The Mistral client for Files API calls. Tests monkeypatch this seam.

    Prefers ``FILES_API_KEY`` (a workspace API key bound as a deployment secret): the worker's
    service-account token is scoped to the Workflows control plane and the public Files API
    refuses it with 401/403. Falls back to the app's own credential when no key is bound.
    """
    from utils.mistral import mistral_client, mistral_client_with_api_key

    api_key = os.environ.get("FILES_API_KEY", "").strip()
    if api_key:
        return mistral_client_with_api_key(api_key)
    return mistral_client()


@workflows.activity(
    name="publish-testlog-file",
    start_to_close_timeout=timedelta(seconds=60),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
)
async def publish_testlog_file(params: PublishTestLogFileInput) -> PublishedFile:
    """Upload the workbook to the Mistral Files API; return its ``file_id`` and ``signed_url``.

    The upload is authenticated by ``FILES_API_KEY`` when bound (the worker's service-account
    token is scoped to the Workflows control plane and ``/v1/files`` refuses it) and published
    with workspace visibility, so any workspace member can download it with their own token from
    ``/v1/files/{file_id}/content`` — ``file_id`` alone is not a capability. A short-lived signed
    URL (shortest TTL the API accepts) is minted next to it for clickable chat links. Every call
    uploads a fresh copy — no caching, no eager deletion of previous uploads — so each returned
    link has the full retention window; the retention purge is the only cleanup and bounds the
    effective link lifetime to ≤ 35 min. Every upload is registered for the purge. A Mistral API
    call, so it stays out of ``GITHUB_API_RATE_LIMIT``. Any upload failure resolves to an empty
    ``PublishedFile`` so the inline artifact path keeps working; a signed-URL failure only
    empties ``signed_url``; the key/token never appears in the result or the logs.
    """
    import base64
    import structlog

    logger = structlog.get_logger("workflows.publish_testlog_file")
    try:
        client = _files_client()
        content = base64.b64decode(params.base64_content)
        upload = await client.files.upload_async(
            file={
                "file_name": params.file_name,
                "content": content,
                "content_type": XLSX_MEDIA_TYPE,
            },
            purpose="ocr",
            visibility="workspace",
        )
        file_id = str(upload.id)
        published = await _refresh_signed_url(client, PublishedFile(file_id=file_id), logger)
        _published_registry[file_id] = _now()
        logger.info(
            "publish_testlog_file: uploaded",
            file_id=file_id,
            signed_url_minted=bool(published.signed_url),
            size_bytes=len(content),
        )
        return published
    except Exception as error:
        status = getattr(error, "status_code", None)
        logger.warning(
            "publish_testlog_file: upload failed",
            error=type(error).__name__,
            status=status,
        )
        return PublishedFile()


class PurgeOldTestLogFilesInput(BaseModel):
    """``purge-old-testlog-files`` takes no business input; the clock is worker-side."""


@workflows.activity(
    name="purge-old-testlog-files",
    start_to_close_timeout=timedelta(seconds=60),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
)
async def purge_old_testlog_files(_: PurgeOldTestLogFilesInput) -> int:
    """Delete the worker-registered Files API uploads older than ``PURGE_MAX_AGE``; return the count.

    Only ids in the process-local registry are ever deleted — ``files.list`` is never used to
    select deletions, so foreign files (even same-named ones) are untouched. A 404 on delete
    means the file is already gone (e.g. deleted manually outside the worker): the entry is
    dropped from the registry. Best-effort:
    any other delete failure is logged (error class + HTTP status, never the key) and the entry
    stays registered for the next tick. A Mistral API call, so it stays out of
    ``GITHUB_API_RATE_LIMIT``.
    """
    import structlog

    logger = structlog.get_logger("workflows.purge_old_testlog_files")
    now = _now()
    max_age = PURGE_MAX_AGE.total_seconds()
    stale = [file_id for file_id, uploaded_at in _published_registry.items() if now - uploaded_at > max_age]
    if not stale:
        return 0
    client = _files_client()
    deleted = 0
    for file_id in stale:
        try:
            await client.files.delete_async(file_id=file_id)
        except Exception as error:
            if getattr(error, "status_code", None) == 404:
                logger.info("purge_old_testlog_files: already gone", file_id=file_id)
            else:
                logger.warning(
                    "purge_old_testlog_files: delete failed",
                    file_id=file_id,
                    error=type(error).__name__,
                    status=getattr(error, "status_code", None),
                )
                continue
        _published_registry.pop(file_id, None)
        deleted += 1
        logger.info("purge_old_testlog_files: deleted", file_id=file_id)
    return deleted


class PurgeTestLogFilesInput(BaseModel):
    """``purge-testlog-files`` takes no business input; it runs on a cron schedule."""


@workflows.workflow.define(name="purge-testlog-files")
class PurgeTestLogFiles:
    """Retention cron (R8/C11): purge the worker's Files API uploads older than 30 min.

    The schedule itself is not declared here — ``@workflow.define(schedules=...)`` is deprecated
    and the worker registers no schedules (see ``entrypoints/worker.py``); the ``*/5 * * * *``
    schedule on the ``update-github-log-worker`` deployment is created through the Workflows
    schedules API (the app's ``schedules`` command) at deploy time.
    """

    @workflows.workflow.entrypoint
    async def run(self, data: PurgeTestLogFilesInput) -> int:
        return await purge_old_testlog_files(PurgeOldTestLogFilesInput())


@workflows.activity(
    name="github-read-testlog",
    start_to_close_timeout=timedelta(seconds=30),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
    rate_limit=GITHUB_API_RATE_LIMIT,
)
async def read_testlog(_: ReadTestLogInput) -> SheetState:
    """GET the workbook: base64 bytes, blob sha and the existing Test IDs."""
    import io

    import httpx

    cfg = _github_config()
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
    try:
        body = response.json()
        content_b64: str = body["content"]
        blob_sha: str = body["sha"]
        if body.get("encoding") != "base64":
            raise ValueError("not base64")
    except (ValueError, KeyError, TypeError):
        raise workflows.WorkflowError("github_log_file_too_large_or_unexpected_response", non_retryable=True) from None

    import base64

    import openpyxl

    try:
        workbook = openpyxl.load_workbook(
            io.BytesIO(base64.b64decode(content_b64)), rich_text=True
        )
        ws = workbook[cfg["sheet"]]
        mapping = _require_headers(ws, cfg["header_row"])
    except workflows.WorkflowError:
        raise
    except (KeyError, ValueError, OSError):
        raise workflows.WorkflowError("github_log_file_not_a_workbook", non_retryable=True) from None

    id_column = mapping["Test ID"]
    existing: list[int] = []
    for row in ws.iter_rows(min_row=cfg["header_row"] + 1, max_row=ws.max_row, max_col=id_column):
        value = row[-1].value
        if isinstance(value, (int, float)):
            existing.append(int(value))
    next_test_id = max(existing, default=0) + 1
    published = await publish_testlog_file(
        PublishTestLogFileInput(
            base64_content=content_b64,
            file_name=os.path.basename(cfg["path"]),
        )
    )
    return SheetState(
        base64_content=content_b64,
        blob_sha=blob_sha,
        next_test_id=next_test_id,
        existing_test_ids=existing,
        headers=list(mapping.keys()),
        file_name=os.path.basename(cfg["path"]),
        file_id=published.file_id,
        signed_url=published.signed_url,
    )


@workflows.activity(
    name="github-commit-testlog",
    # A repeat of a partially applied write must not run twice: the blob sha makes
    # a second PUT fail with 409, so one attempt keeps the failure honest.
    start_to_close_timeout=timedelta(seconds=30),
    retry_policy_max_attempts=1,
    rate_limit=GITHUB_API_RATE_LIMIT,
)
async def commit_testlog(params: CommitTestLogInput) -> CommitResult:
    """Write the entry to the log sheet (append, or update in place) and PUT the workbook."""
    import base64
    import copy
    import io

    import httpx
    import openpyxl

    cfg = _github_config()
    try:
        workbook = openpyxl.load_workbook(
            io.BytesIO(base64.b64decode(params.base64_content)), rich_text=True
        )
        ws = workbook[cfg["sheet"]]
        mapping = _require_headers(ws, cfg["header_row"])
    except workflows.WorkflowError:
        raise
    except (KeyError, ValueError, OSError):
        raise workflows.WorkflowError("github_log_file_not_a_workbook", non_retryable=True) from None

    id_column = mapping["Test ID"]
    if params.update_existing:
        row_index = None
        for row in ws.iter_rows(min_row=cfg["header_row"] + 1, max_row=ws.max_row, max_col=id_column):
            value = row[-1].value
            if isinstance(value, (int, float)) and int(value) == params.test_id:
                row_index = row[0].row
                break
        if row_index is None:
            raise workflows.WorkflowError(
                f"test_id_not_found:{params.test_id}", non_retryable=True
            )
        source_row = None
    else:
        for row in ws.iter_rows(min_row=cfg["header_row"] + 1, max_row=ws.max_row, max_col=id_column):
            value = row[-1].value
            if isinstance(value, (int, float)) and int(value) == params.test_id:
                raise workflows.WorkflowError(
                    f"test_id_already_exists:{params.test_id}", non_retryable=True
                )
        row_index = _last_data_row(ws, cfg["header_row"]) + 1
        source_row = row_index - 1

    values = _normalise_entry(params.entry, _lists_values(workbook, cfg["lists_sheet"]))
    values["Test ID"] = params.test_id

    for header, value in values.items():
        if header not in mapping:
            continue
        if params.update_existing and value is None:
            continue  # not provided: keep the existing cell content
        target = ws.cell(row=row_index, column=mapping[header], value=value)
        if params.update_existing:
            continue  # in-place update: keep the existing cell style
        if source_row > cfg["header_row"]:
            src = ws.cell(row=source_row, column=mapping[header])
            target.font = copy.copy(src.font)
            target.border = copy.copy(src.border)
            target.fill = copy.copy(src.fill)
            target.alignment = copy.copy(src.alignment)
            target.number_format = src.number_format

    _rebuild_data_validations(workbook, cfg["lists_sheet"], cfg["last_row"])

    buffer = io.BytesIO()
    workbook.save(buffer)
    new_b64 = base64.b64encode(buffer.getvalue()).decode("ascii")

    try:
        async with _github_async_client(cfg) as client:
            response = await client.put(
                _contents_url(cfg),
                json={
                    "message": params.commit_message,
                    "content": new_b64,
                    "sha": params.blob_sha,
                    "branch": cfg["branch"],
                },
                headers=_auth_headers(cfg),
            )
    except httpx.RequestError:
        raise workflows.WorkflowError("github_api_unavailable") from None
    _require_ok(response, 200, 201)
    try:
        body = response.json()
        return CommitResult(
            commit_sha=body["commit"]["sha"],
            commit_url=body["commit"]["html_url"],
            file_url=body["content"]["html_url"],
            new_blob_sha=body["content"]["sha"],
        )
    except (ValueError, KeyError, TypeError):
        raise workflows.WorkflowError("github_unexpected_response", non_retryable=True) from None


@workflows.activity(
    name="github-verify-testlog",
    start_to_close_timeout=timedelta(seconds=30),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
    rate_limit=GITHUB_API_RATE_LIMIT,
)
async def verify_testlog(params: VerifyTestLogInput) -> VerifyResult:
    """GET the file back and confirm the committed row is really in it."""
    import base64
    import io

    import httpx
    import openpyxl

    cfg = _github_config()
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
    try:
        body = response.json()
        if body.get("sha") != params.expected_blob_sha:
            return VerifyResult(verified=False, detail="blob sha changed after commit")
        workbook = openpyxl.load_workbook(io.BytesIO(base64.b64decode(body["content"])))
        ws = workbook[cfg["sheet"]]
        mapping = _require_headers(ws, cfg["header_row"])
    except workflows.WorkflowError:
        raise
    except (KeyError, ValueError, TypeError, OSError):
        raise workflows.WorkflowError("github_unexpected_response", non_retryable=True) from None

    # Publish the post-commit blob, so an update's output points at the workbook as committed.
    published = await publish_testlog_file(
        PublishTestLogFileInput(
            base64_content=body["content"],
            file_name=os.path.basename(cfg["path"]),
        )
    )

    id_column = mapping["Test ID"]
    question_column = mapping["Question received"]
    for row in ws.iter_rows(min_row=cfg["header_row"] + 1, max_row=ws.max_row):
        test_id = row[id_column - 1].value if len(row) >= id_column else None
        if isinstance(test_id, (int, float)) and int(test_id) == params.test_id:
            question = row[question_column - 1].value if len(row) >= question_column else None
            if question == params.question:
                return VerifyResult(verified=True, detail="row found with matching question", file_id=published.file_id, signed_url=published.signed_url)
            return VerifyResult(verified=False, detail="row found but question differs", file_id=published.file_id, signed_url=published.signed_url)
    return VerifyResult(verified=False, detail="row not found in file after commit", file_id=published.file_id, signed_url=published.signed_url)


@workflows.workflow.define(name="update-github-log")
class UpdateGitHubLog:
    @workflows.workflow.entrypoint
    async def run(self, data: UpdateGitHubLogInput) -> UpdateGitHubLogOutput:
        state = await read_testlog(ReadTestLogInput())
        entry = data.entry
        question = entry.question.strip()
        test_id = entry.test_id if entry.test_id is not None else state.next_test_id
        if data.update_existing:
            if entry.test_id is None:
                raise workflows.WorkflowError(
                    "Updating requires an explicit test_id in the entry", non_retryable=True
                )
            if test_id not in state.existing_test_ids:
                raise workflows.WorkflowError(
                    f"Test ID {test_id} not found in the log", non_retryable=True
                )
        elif test_id in state.existing_test_ids:
            raise workflows.WorkflowError(
                f"Test ID {test_id} already exists in the log", non_retryable=True
            )
        message = data.commit_message or (
            f"Add test {test_id}: '{question[:80]}' (quality {entry.quality})"
        )
        if data.dry_run:
            return UpdateGitHubLogOutput(
                dry_run=True,
                test_id=test_id,
                message=f"DRY RUN — would commit: {message}",
                file_id=state.file_id,
                signed_url=state.signed_url,
            )
        commit = await commit_testlog(
            CommitTestLogInput(
                base64_content=state.base64_content,
                blob_sha=state.blob_sha,
                entry=entry.model_copy(update={"question": question}),
                test_id=test_id,
                commit_message=message,
                update_existing=data.update_existing,
            )
        )
        verify = await verify_testlog(
            VerifyTestLogInput(
                expected_blob_sha=commit.new_blob_sha,
                test_id=test_id,
                question=question,
            )
        )
        if not verify.verified:
            raise workflows.WorkflowError(
                f"Commit verification failed: {verify.detail}", non_retryable=True
            )
        return UpdateGitHubLogOutput(
            dry_run=False,
            test_id=test_id,
            message=message,
            commit_sha=commit.commit_sha,
            commit_url=commit.commit_url,
            file_url=commit.file_url,
            verified=True,
            file_id=verify.file_id or state.file_id,
            signed_url=verify.signed_url or state.signed_url,
        )

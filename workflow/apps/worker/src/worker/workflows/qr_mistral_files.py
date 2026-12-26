"""Mistral Files API operations for the QA records workbook: publish and retention purge.

``publish-testlog-file`` uploads the workbook so the chat can offer it as a
download (``file_id`` plus a short-lived ``signed_url``); ``purge-testlog-files``
is the retention cron that deletes the worker's own uploads older than
``PURGE_MAX_AGE``. Both live here together because they share the
process-local ``_published_registry``: the purge only ever deletes uploads
this process registered. The storage port lives in ``qa_records_client.py``,
the workbook logic in ``qa_records_workbook.py``; the orchestrating activities
are in ``update_qa_records.py``.
"""

from __future__ import annotations

import os
import time
from datetime import timedelta

import mistralai.workflows as workflows
from pydantic import BaseModel, ConfigDict, Field

from worker.workflows.qa_records_workbook import XLSX_MEDIA_TYPE

#: Signed-URL lifetime in hours: the shortest the Files API accepts (valid range 1-168 h).
#: The retention purge (PURGE_MAX_AGE) bounds the effective link lifetime to <= 35 min anyway.
SIGNED_URL_EXPIRY_HOURS = 1

#: Files API uploads older than this are deleted by the ``purge-testlog-files`` cron (R8/C11).
PURGE_MAX_AGE = timedelta(minutes=30)


class PublishQaRecordsFileInput(BaseModel):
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
            "publish_qa_records_file: signed url minting failed",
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
async def publish_qa_records_file(params: PublishQaRecordsFileInput) -> PublishedFile:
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

    logger = structlog.get_logger("workflows.publish_qa_records_file")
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
            "publish_qa_records_file: uploaded",
            file_id=file_id,
            signed_url_minted=bool(published.signed_url),
            size_bytes=len(content),
        )
        return published
    except Exception as error:
        status = getattr(error, "status_code", None)
        logger.warning(
            "publish_qa_records_file: upload failed",
            error=type(error).__name__,
            status=status,
        )
        return PublishedFile()


class PurgeOldQaRecordsFilesInput(BaseModel):
    """``purge-old-testlog-files`` takes no business input; the clock is worker-side."""


@workflows.activity(
    name="purge-old-testlog-files",
    start_to_close_timeout=timedelta(seconds=60),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
)
async def purge_old_qa_records_files(_: PurgeOldQaRecordsFilesInput) -> int:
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

    logger = structlog.get_logger("workflows.purge_old_qa_records_files")
    now = _now()
    max_age = PURGE_MAX_AGE.total_seconds()
    stale = [
        file_id
        for file_id, uploaded_at in _published_registry.items()
        if now - uploaded_at > max_age
    ]
    if not stale:
        return 0
    client = _files_client()
    deleted = 0
    for file_id in stale:
        try:
            await client.files.delete_async(file_id=file_id)
        except Exception as error:
            if getattr(error, "status_code", None) == 404:
                logger.info("purge_old_qa_records_files: already gone", file_id=file_id)
            else:
                logger.warning(
                    "purge_old_qa_records_files: delete failed",
                    file_id=file_id,
                    error=type(error).__name__,
                    status=getattr(error, "status_code", None),
                )
                continue
        _published_registry.pop(file_id, None)
        deleted += 1
        logger.info("purge_old_qa_records_files: deleted", file_id=file_id)
    return deleted


class PurgeQaRecordsFilesInput(BaseModel):
    """``purge-testlog-files`` takes no business input; it runs on a cron schedule."""


@workflows.workflow.define(name="purge-testlog-files")
class PurgeQaRecordsFiles:
    """Retention cron (R8/C11): purge the worker's Files API uploads older than 30 min.

    The schedule itself is not declared here — ``@workflow.define(schedules=...)`` is deprecated
    and the worker registers no schedules (see ``entrypoints/worker.py``); the ``*/5 * * * *``
    schedule on the ``update-github-log-worker`` deployment is created through the Workflows
    schedules API (the app's ``schedules`` command) at deploy time.
    """

    @workflows.workflow.entrypoint
    async def run(self, data: PurgeQaRecordsFilesInput) -> int:
        return await purge_old_qa_records_files(PurgeOldQaRecordsFilesInput())

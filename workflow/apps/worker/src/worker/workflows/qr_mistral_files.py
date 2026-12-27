# Publishes the QA test log workbook to Mistral's Files API and hands out a
# short-lived signed URL, plus a cron that deletes uploads older than 30
# minutes so stale links don't linger.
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

    @workflows.workflow.entrypoint
    async def run(self, data: PurgeQaRecordsFilesInput) -> int:
        return await purge_old_qa_records_files(PurgeOldQaRecordsFilesInput())

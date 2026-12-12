"""Copy the current ``Response Repository Matrix.xlsx`` from the GitHub repository to a Cloudflare R2 bucket.

Standalone sibling of ``download-testlog``: it GETs the workbook through the same
``read_testlog`` activity (same workspace credential, same rate limit, same structure
checks) and then uploads the bytes to R2 through the ``r2-upload-testlog`` activity, so the
bucket always holds the last committed version of the matrix. The run is independent of
``update-github-log``: start it on demand (or on a schedule) whenever the R2 copy should be
refreshed.

The R2 connection follows the same rule as the GitHub one: the deployment binds the
workspace secrets as ``R2_ACCESS_KEY_ID``, ``R2_SECRET_ACCESS_KEY``, ``R2_ENDPOINT_URL``
and ``R2_BUCKET_NAME``, and every R2 call happens inside an activity, so the credentials
never cross the workflow boundary and never appear in logs or results. R2 is
S3-compatible, so the upload is a plain ``put_object`` with boto3 (region ``auto``, SigV4,
path-style addressing). The object key is fixed (``R2_OBJECT_KEY``, default: the file
name) and overwritten on every run. A failed upload fails the run — the transfer is this
workflow's only purpose — after the activity retry policy has had its attempts; missing
configuration is non-retryable.

Run shape (deterministic workflow, side effects in activities)::

    read_testlog        GET the workbook (bytes + blob sha + file name; also publishes
                        it to the Mistral Files API, like ``download-testlog``)
    r2_upload_testlog   put_object the bytes to the fixed key in the configured bucket
"""

from __future__ import annotations

import os
from datetime import timedelta

import mistralai.workflows as workflows
from pydantic import BaseModel, ConfigDict

from worker.workflows.update_github_log import (
    XLSX_MEDIA_TYPE,
    ReadTestLogInput,
    read_testlog,
)


class SyncTestLogToR2Input(BaseModel):
    """``sync-testlog-to-r2`` takes no business input; its configuration is worker env."""


class R2UploadInput(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    base64_content: str
    file_name: str


class R2UploadResult(BaseModel):
    synced: bool
    bucket: str
    key: str


class SyncTestLogToR2Output(BaseModel):
    file_name: str
    blob_sha: str
    size_bytes: int
    r2_bucket: str
    r2_key: str


def _r2_config() -> dict[str, str | None]:
    """Read the worker's R2 configuration from the environment.

    The credentials only go to ``_r2_client``; ``R2_ENDPOINT_URL`` must be https.
    """
    endpoint = os.environ.get("R2_ENDPOINT_URL", "")
    if endpoint and not endpoint.startswith("https://"):
        raise workflows.WorkflowError("r2_endpoint_url_not_https", non_retryable=True)
    values = {
        "access_key_id": os.environ.get("R2_ACCESS_KEY_ID", ""),
        "secret_access_key": os.environ.get("R2_SECRET_ACCESS_KEY", ""),
        "endpoint_url": endpoint,
        "bucket": os.environ.get("R2_BUCKET_NAME", ""),
        "object_key": os.environ.get("R2_OBJECT_KEY", "").strip() or None,
    }
    missing = [name for name, value in values.items() if not value and name != "object_key"]
    if missing:
        raise workflows.WorkflowError(
            f"r2_not_configured:missing {', '.join(missing)}", non_retryable=True
        )
    return values


def _r2_client(cfg: dict[str, str | None]) -> object:
    """Build the boto3 S3 client for R2. Tests monkeypatch this seam."""
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=cfg["endpoint_url"],
        aws_access_key_id=cfg["access_key_id"],
        aws_secret_access_key=cfg["secret_access_key"],
        region_name="auto",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    )


def _r2_error_detail(error: BaseException) -> tuple[str, bool]:
    """``(detail, retryable)`` for an R2 call failure; never includes credentials."""
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        code = response.get("Error", {}).get("Code") or type(error).__name__
        detail = f"{code}({status})" if status is not None else str(code)
        retryable = status is None or status == 429 or status >= 500
        return detail, retryable
    return type(error).__name__, True


@workflows.activity(
    name="r2-upload-testlog",
    start_to_close_timeout=timedelta(seconds=60),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
)
async def r2_upload_testlog(params: R2UploadInput) -> R2UploadResult:
    """Upload the workbook bytes to the fixed object key in the configured R2 bucket.

    The key defaults to the file name and is overwritten on every run, so the bucket always
    holds the last version. An S3/R2 call, so it stays out of ``GITHUB_API_RATE_LIMIT``.
    Configuration errors are non-retryable; 4xx responses are non-retryable, 429/5xx and
    network errors are retried by the activity retry policy. The credentials never appear
    in the result or the logs.
    """
    import base64

    import structlog

    logger = structlog.get_logger("workflows.r2_upload_testlog")
    cfg = _r2_config()
    bucket = cfg["bucket"]
    key = cfg["object_key"] or params.file_name
    try:
        client = _r2_client(cfg)
        body = base64.b64decode(params.base64_content)
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=body,
            ContentType=XLSX_MEDIA_TYPE,
        )
    except workflows.WorkflowError:
        raise
    except Exception as error:
        detail, retryable = _r2_error_detail(error)
        logger.warning("r2_upload_testlog: upload failed", bucket=bucket, key=key, error=detail)
        raise workflows.WorkflowError(
            f"r2_upload_failed:{detail}", non_retryable=not retryable
        ) from None
    logger.info(
        "r2_upload_testlog: uploaded",
        bucket=bucket,
        key=key,
        size_bytes=len(body),
    )
    return R2UploadResult(synced=True, bucket=bucket, key=key)


@workflows.workflow.define(name="sync-testlog-to-r2")
class SyncTestLogToR2:
    """Copy the current workbook from GitHub to R2, independently of ``update-github-log``."""

    @workflows.workflow.entrypoint
    async def run(self, data: SyncTestLogToR2Input) -> SyncTestLogToR2Output:
        import base64

        state = await read_testlog(ReadTestLogInput())
        upload = await r2_upload_testlog(
            R2UploadInput(
                base64_content=state.base64_content,
                file_name=state.file_name,
            )
        )
        return SyncTestLogToR2Output(
            file_name=state.file_name,
            blob_sha=state.blob_sha,
            size_bytes=len(base64.b64decode(state.base64_content)),
            r2_bucket=upload.bucket,
            r2_key=upload.key,
        )

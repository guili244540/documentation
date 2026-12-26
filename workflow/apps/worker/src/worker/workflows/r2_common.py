"""Shared R2 backup plumbing: credentials, S3 client, ``R2_ADDITIONAL`` parsing, uploads."""

from __future__ import annotations

import os

import mistralai.workflows as workflows
from pydantic import BaseModel

from worker.workflows.qa_records_workbook import XLSX_MEDIA_TYPE


def _r2_config() -> dict[str, str]:
    """Read the worker's R2 credentials from the environment.

    The credentials only go to ``_r2_client``; ``R2_ENDPOINT_URL`` must be https.
    Buckets come from ``R2_ADDITIONAL`` (``destbucket`` per section), not from env.
    """
    endpoint = os.environ.get("R2_ENDPOINT_URL", "")
    if endpoint and not endpoint.startswith("https://"):
        raise workflows.WorkflowError("r2_endpoint_url_not_https", non_retryable=True)
    values = {
        "access_key_id": os.environ.get("R2_ACCESS_KEY_ID", ""),
        "secret_access_key": os.environ.get("R2_SECRET_ACCESS_KEY", ""),
        "endpoint_url": endpoint,
    }
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise workflows.WorkflowError(
            f"r2_not_configured:missing {', '.join(missing)}", non_retryable=True
        )
    return values


def _r2_client(cfg: dict[str, str]) -> object:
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


class BackupSection(BaseModel):
    """One ``R2_ADDITIONAL`` section: what to back up, and where."""

    names: list[str]
    bucket: str
    root: str
    subfolder: str


def _backup_section(
    data: dict[str, object], section: str, origin: str, default_subfolder: str
) -> BackupSection | None:
    """Parse one ``R2_ADDITIONAL`` section; ``None`` when the section is absent.

    Malformed values are non-retryable configuration errors.
    """
    section_cfg = data.get(section)
    if section_cfg is None:
        return None
    if not isinstance(section_cfg, dict):
        raise workflows.WorkflowError("r2_additional_not_an_object", non_retryable=True)
    found_origin = section_cfg.get("origin")
    if found_origin != origin:
        raise workflows.WorkflowError(
            f"r2_backup_origin_unsupported:{found_origin}", non_retryable=True
        )
    names = section_cfg.get("list") or []
    if not isinstance(names, list) or not all(
        isinstance(name, str) and name.strip() for name in names
    ):
        raise workflows.WorkflowError(
            f"r2_backup_{section}_list_invalid", non_retryable=True
        )
    bucket = section_cfg.get("destbucket")
    if not isinstance(bucket, str) or not bucket.strip():
        raise workflows.WorkflowError(
            f"r2_backup_destbucket_not_configured:{section}", non_retryable=True
        )
    root = str(section_cfg.get("destfolder") or "bk").strip("/") or "bk"
    subfolder = str(section_cfg.get("destsubfolder") or default_subfolder).strip("/")
    return BackupSection(
        names=list(dict.fromkeys(name.strip() for name in names)),
        bucket=bucket.strip(),
        root=root,
        subfolder=subfolder,
    )


class BackupConfig(BaseModel):
    """The parsed ``R2_ADDITIONAL`` sections; unknown sections are ignored."""

    file: BackupSection | None = None
    skill: BackupSection | None = None
    envvar: BackupSection | None = None
    envvarnodisplay: BackupSection | None = None


def _backup_config() -> BackupConfig:
    """Parse ``R2_ADDITIONAL`` into its backup sections.

    The env var is required: it is the only source of backup destinations. Each
    section is optional, but at least one must be present. Malformed values are
    non-retryable configuration errors.
    """
    import json

    raw = os.environ.get("R2_ADDITIONAL", "").strip()
    if not raw:
        raise workflows.WorkflowError(
            "r2_not_configured:missing R2_ADDITIONAL", non_retryable=True
        )
    try:
        data = json.loads(raw)
    except ValueError:
        raise workflows.WorkflowError("r2_additional_not_json", non_retryable=True) from None
    if not isinstance(data, dict):
        raise workflows.WorkflowError("r2_additional_not_an_object", non_retryable=True)
    config = BackupConfig(
        file=_backup_section(data, "file", "gitrepo", ""),
        skill=_backup_section(data, "skill", "aiskill", "skills"),
        envvar=_backup_section(data, "envvar", "mistral workflows", "env"),
        envvarnodisplay=_backup_section(data, "envvarnodisplay", "mistral workflows", "env"),
    )
    sections = (config.file, config.skill, config.envvar, config.envvarnodisplay)
    if all(section is None for section in sections):
        raise workflows.WorkflowError(
            "r2_not_configured:no backup section in R2_ADDITIONAL",
            non_retryable=True,
        )
    return config


def _backup_key(section: BackupSection, ts: str, name: str) -> str:
    """``<root>/<ts>/<subfolder>/<name>``; the subfolder level is omitted when empty."""
    parts = [section.root, ts]
    if section.subfolder:
        parts.append(section.subfolder)
    parts.append(name)
    return "/".join(parts)


def _content_type(path: str) -> str:
    """Static content-type map — no ``mimetypes``, whose table is platform-dependent."""
    suffix = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return {
        "xlsx": XLSX_MEDIA_TYPE,
        "md": "text/markdown",
    }.get(suffix, "application/octet-stream")


def _r2_context(logger_name: str) -> tuple[BackupConfig, object, object]:
    """``(parsed R2_ADDITIONAL config, R2 client, logger)`` for one activity.

    Replaces the repeated ``_r2_config()`` / ``_backup_config()`` / ``_r2_client()`` /
    logger boilerplate. Tests monkeypatch ``_r2_client`` on this module.
    """
    import structlog

    cfg = _r2_config()
    return _backup_config(), _r2_client(cfg), structlog.get_logger(logger_name)


def _upload_object(
    r2: object, bucket: str, key: str, body: bytes, content_type: str
) -> str | None:
    """``put_object`` one object; returns the error detail on failure, ``None`` on success."""
    try:
        r2.put_object(Bucket=bucket, Key=key, Body=body, ContentType=content_type)
    except Exception as error:
        detail, _ = _r2_error_detail(error)
        return detail
    return None


def _pretty_json(value: str) -> str:
    """Pretty-print JSON object/array values (indent 2); keep other values raw."""
    import json

    try:
        parsed = json.loads(value)
    except ValueError:
        return value
    if isinstance(parsed, (dict, list)):
        return json.dumps(parsed, indent=2)
    return value


def _envvar_content(name: str, secret: bool) -> tuple[str, str]:
    """``(content, note)`` for one variable; ``note`` flags empty/missing values.

    Missing → ``Not found``, empty → ``empty`` (full markers, also for secrets);
    secrets are truncated to their last 3 characters, other values are complete
    (JSON object/array values pretty-printed). The content goes only to R2, never
    to results or logs.
    """
    value = os.environ.get(name)
    if value is None:
        return "Not found", "Not found"
    if not value:
        return "empty", "empty"
    if secret:
        return value[-3:], ""
    return _pretty_json(value), ""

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
path-style addressing). Every run writes under its own backup folder ``bk/<ts>``, where
``<ts>`` is the 14-digit UTC timestamp ``YYYYMMDDHHMISS``: the workbook lands at
``bk/<ts>/<file name>`` and the skills at ``bk/<ts>/<destsubfolder>/<name>.md``, so each run
keeps its own backup folder instead of overwriting the previous one. An explicit
``R2_OBJECT_KEY`` is still used verbatim (no prefix) as an escape hatch. Every run also
prunes ``bk/`` (see ``r2_prune_backups``): folders older than 1 year are deleted, folders
older than 1 week survive only as the newest folder of their calendar month, and newer
folders are all kept. A failed upload fails the run — the transfer is this workflow's
only purpose — after the activity retry policy has had its attempts; missing configuration
is non-retryable. Pruning is best-effort: its errors are reported in the output, not raised.

Run shape (deterministic workflow, side effects in activities)::

    r2_backup_prefix    mint the run's ``bk/<ts>`` backup folder (UTC clock read, inside
                        an activity so the workflow stays deterministic)
    r2_prune_backups    delete old ``bk/<ts>/`` folders per the retention policy
                        (best-effort; results reported in the output)
    read_testlog        GET the workbook (bytes + blob sha + file name; also publishes
                        it to the Mistral Files API, like ``download-testlog``)
    r2_upload_testlog   put_object the bytes to ``bk/<ts>/<file name>`` in the configured
                        bucket (``R2_OBJECT_KEY``, when set, is used verbatim)
    r2_backup_skills    when ``R2_ADDITIONAL`` names skills, back each up as
                        ``bk/<ts>/<destsubfolder>/<name>.md`` (SKILL.md form, restorable
                        via ``write_skill``) in ``destbucket`` — best-effort, secondary
                        to the workbook copy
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
    backup_prefix: str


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
    r2_backup_prefix: str
    skills_backed_up: list[str] = []
    skills_failed: list[str] = []
    pruned_folders: int = 0
    pruned_objects: int = 0
    prune_errors: list[str] = []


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


def _backup_prefix_now() -> str:
    """The run's backup folder ``bk/<ts>`` with ``<ts>`` = ``YYYYMMDDHHMISS`` (UTC).

    Tests monkeypatch this seam.
    """
    from datetime import UTC, datetime

    return "bk/" + datetime.now(UTC).strftime("%Y%m%d%H%M%S")


class BackupPrefixInput(BaseModel):
    """``r2-backup-prefix`` takes no business input."""


class BackupPrefixResult(BaseModel):
    prefix: str


@workflows.activity(
    name="r2-backup-prefix",
    start_to_close_timeout=timedelta(seconds=10),
)
async def r2_backup_prefix(params: BackupPrefixInput) -> BackupPrefixResult:
    """Mint the run's ``bk/<ts>`` backup folder (UTC).

    A clock read, so it lives in an activity and the workflow stays deterministic: the
    workflow calls this once per run and passes the prefix to the prune, upload and backup
    activities, so every object of the run lands in the same backup folder.
    """
    return BackupPrefixResult(prefix=_backup_prefix_now())


class PruneBackupsInput(BaseModel):
    """``r2-prune-backups`` takes the run's timestamp as ``now`` (UTC, ``YYYYMMDDHHMISS``)."""

    now_ts: str


class PruneBackupsResult(BaseModel):
    deleted_folders: list[str] = []
    deleted_objects: int = 0
    errors: list[str] = []


_BACKUP_ROOT = "bk/"
_TS_FORMAT = "%Y%m%d%H%M%S"
_ONE_WEEK = timedelta(weeks=1)
_ONE_YEAR = timedelta(days=365)


def _parse_ts(ts: str) -> object:
    """Parse a 14-digit ``YYYYMMDDHHMISS`` folder name as an aware UTC datetime."""
    from datetime import UTC, datetime

    return datetime.strptime(ts, _TS_FORMAT).replace(tzinfo=UTC)


def _folders_to_delete(folder_ts: list[str], now_ts: str) -> list[str]:
    """Apply the retention policy to the timestamped ``bk/`` subfolders.

    Folders older than 1 year are all deleted; folders older than 1 week survive only
    as the newest folder of their calendar month (``YYYYMM``); newer folders are all
    kept. ``folder_ts`` holds bare 14-digit names, ``now_ts`` the run's timestamp.
    """
    now = _parse_ts(now_ts)
    by_month: dict[str, str] = {}
    for ts in folder_ts:
        month = ts[:6]
        if month not in by_month or ts > by_month[month]:
            by_month[month] = ts
    to_delete = []
    for ts in folder_ts:
        age = now - _parse_ts(ts)
        if age > _ONE_YEAR:
            to_delete.append(ts)
        elif age > _ONE_WEEK and by_month[ts[:6]] != ts:
            to_delete.append(ts)
    return to_delete


@workflows.activity(
    name="r2-prune-backups",
    start_to_close_timeout=timedelta(seconds=120),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
)
async def r2_prune_backups(params: PruneBackupsInput) -> PruneBackupsResult:
    """Prune old ``bk/<ts>/`` backup folders in the configured R2 bucket.

    Lists every object under ``bk/``, groups the keys by their first path segment (the
    ``<ts>`` folder), and deletes the folders selected by the retention policy: older than
    1 year → all deleted; older than 1 week → only the newest folder of each calendar
    month is kept; newer → all kept. Segments that are not 14-digit timestamps are left
    untouched. Best-effort: listing/deletion errors are collected in ``errors`` and do
    not fail the run; missing ``R2_*`` configuration stays non-retryable. Deletion uses
    batched ``delete_objects`` (1000 keys per call). Credentials never appear in the
    result or the logs.
    """
    import re

    import structlog

    logger = structlog.get_logger("workflows.r2_prune_backups")
    cfg = _r2_config()
    bucket = cfg["bucket"]
    client = _r2_client(cfg)
    keys_by_folder: dict[str, list[str]] = {}
    errors: list[str] = []
    try:
        token = None
        while True:
            page = client.list_objects_v2(
                Bucket=bucket, Prefix=_BACKUP_ROOT, ContinuationToken=token
            )
            for obj in page.get("Contents") or []:
                key = obj["Key"]
                segment = key[len(_BACKUP_ROOT):].split("/", 1)[0]
                if re.fullmatch(r"\d{14}", segment):
                    keys_by_folder.setdefault(segment, []).append(key)
            if not page.get("IsTruncated"):
                break
            token = page.get("NextContinuationToken")
    except Exception as error:
        detail, _ = _r2_error_detail(error)
        logger.warning("r2_prune_backups: list failed", bucket=bucket, error=detail)
        errors.append(f"list:{detail}")
        return PruneBackupsResult(errors=errors)
    to_delete = _folders_to_delete(sorted(keys_by_folder), params.now_ts)
    deleted_folders: list[str] = []
    deleted_objects = 0
    for ts in to_delete:
        keys = keys_by_folder[ts]
        folder_ok = True
        for start in range(0, len(keys), 1000):
            batch = keys[start : start + 1000]
            try:
                client.delete_objects(
                    Bucket=bucket,
                    Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True},
                )
            except Exception as error:
                detail, _ = _r2_error_detail(error)
                logger.warning(
                    "r2_prune_backups: delete failed", bucket=bucket, folder=ts, error=detail
                )
                errors.append(f"delete:{ts}:{detail}")
                folder_ok = False
                continue
            deleted_objects += len(batch)
        if folder_ok:
            deleted_folders.append(ts)
    if deleted_folders:
        logger.info(
            "r2_prune_backups: pruned",
            bucket=bucket,
            folders=deleted_folders,
            objects=deleted_objects,
        )
    return PruneBackupsResult(
        deleted_folders=deleted_folders, deleted_objects=deleted_objects, errors=errors
    )


@workflows.activity(
    name="r2-upload-testlog",
    start_to_close_timeout=timedelta(seconds=60),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
)
async def r2_upload_testlog(params: R2UploadInput) -> R2UploadResult:
    """Upload the workbook bytes to the run's timestamped key in the configured R2 bucket.

    The key defaults to ``<backup_prefix>/<file name>`` (``bk/<ts>``), so every run
    keeps its own backup folder; an explicit ``R2_OBJECT_KEY`` is used verbatim instead.
    An S3/R2 call, so it stays out of ``GITHUB_API_RATE_LIMIT``.
    Configuration errors are non-retryable; 4xx responses are non-retryable, 429/5xx and
    network errors are retried by the activity retry policy. The credentials never appear
    in the result or the logs.
    """
    import base64

    import structlog

    logger = structlog.get_logger("workflows.r2_upload_testlog")
    cfg = _r2_config()
    bucket = cfg["bucket"]
    key = cfg["object_key"] or f"{params.backup_prefix}/{params.file_name}"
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


class BackupSkillsInput(BaseModel):
    """``r2-backup-skills`` takes the run's backup prefix; its configuration is worker env."""

    backup_prefix: str


class BackupSkillsResult(BaseModel):
    backed_up: list[str] = []
    failed: list[str] = []


def _skills_backup_config(cfg: dict[str, str | None]) -> dict[str, object] | None:
    """Parse the ``R2_ADDITIONAL`` env var into a skill-backup config.

    Expected shape: ``{"skill": {"origin": "aiskill", "list": [...], "destbucket": ...,
    "destfolder": ..., "destsubfolder": ...}}``. Unset/empty, or no ``skill`` key, means
    no skill backup. ``destbucket`` falls back to the workbook bucket. The subfolder
    inside the run's ``bk/<ts>/`` prefix resolves as ``destsubfolder`` → legacy
    ``destfolder`` → ``skills``; ``destfolder`` is otherwise ignored — the ``bk/`` root
    stays hardcoded until it becomes configurable. Malformed values are non-retryable
    configuration errors.
    """
    import json

    raw = os.environ.get("R2_ADDITIONAL", "").strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        raise workflows.WorkflowError("r2_additional_not_json", non_retryable=True) from None
    if not isinstance(data, dict):
        raise workflows.WorkflowError("r2_additional_not_an_object", non_retryable=True)
    skill_cfg = data.get("skill")
    if skill_cfg is None:
        return None
    if not isinstance(skill_cfg, dict):
        raise workflows.WorkflowError("r2_additional_not_an_object", non_retryable=True)
    origin = skill_cfg.get("origin")
    if origin != "aiskill":
        raise workflows.WorkflowError(
            f"r2_backup_origin_unsupported:{origin}", non_retryable=True
        )
    names = skill_cfg.get("list") or []
    if not isinstance(names, list) or not all(
        isinstance(name, str) and name.strip() for name in names
    ):
        raise workflows.WorkflowError("r2_backup_skill_list_invalid", non_retryable=True)
    bucket = skill_cfg.get("destbucket") or cfg["bucket"]
    subfolder = skill_cfg.get("destsubfolder") or skill_cfg.get("destfolder")
    folder = str(subfolder or "skills").strip("/")
    return {"names": [name.strip() for name in names], "bucket": bucket, "folder": folder}


def _skills_client() -> object:
    """The Mistral client for the skills API. Tests monkeypatch this seam.

    Uses ``FILES_API_KEY`` — the same workspace API key as the Files API calls — and
    falls back to the app's own credential. The worker's service-account token is
    scoped to the Workflows control plane.
    """
    from utils.mistral import mistral_client, mistral_client_with_api_key

    api_key = os.environ.get("FILES_API_KEY", "").strip()
    if api_key:
        return mistral_client_with_api_key(api_key)
    return mistral_client()


async def _fetch_skill(client: object, name: str) -> object | None:
    """Resolve a skill by name and fetch its full definition (latest version).

    ``list_async`` returns a pagination wrapper (``SkillsListResponse``): the current page
    is ``wrapper.result`` (with ``data``/``next_page_token``) and ``await wrapper.next()``
    yields the next wrapper or ``None``. The list endpoint only projects
    ``definition.description``; body and assets are read one skill at a time with GetSkill
    at a concrete version, so the version is taken from the list entry (``latest_version``,
    falling back to its own ``version``). Returns ``None`` when the skill is absent.
    """
    page = await client.beta.skills.list_async(page_size=100)
    while page is not None:
        for skill in page.result.data or []:
            if skill.name == name:
                version = getattr(skill, "latest_version", None) or skill.version
                return await client.beta.skills.get_async(skill_id=skill.id, version=version)
        page = await page.next()
    return None


def _skill_to_markdown(skill: object) -> str:
    """Serialise a skill as SKILL.md (frontmatter + body) — the form ``write_skill`` accepts.

    Tolerates a missing definition (the SDK models it as optional): the caller guards
    against it, and every field access here is defensive so a partial response can never
    raise ``AttributeError``.
    """
    import json

    definition = getattr(skill, "definition", None)
    description = getattr(definition, "description", None) if definition else None
    body = getattr(definition, "body", None) if definition else None
    lines = ["---", f"name: {skill.name}"]
    if description:
        lines.append(f"description: {json.dumps(description)}")
    lines.append(f"version: {skill.version}")
    if skill.sharing_scope:
        lines.append(f"sharing: {skill.sharing_scope}")
    if skill.aliases:
        lines.append("aliases:")
        lines.extend(f"- {alias}" for alias in skill.aliases)
    if skill.notes:
        lines.append(f"notes: {json.dumps(skill.notes)}")
    lines.extend(["---", "", body or "", ""])
    return "\n".join(lines)


def _skill_assets(skill: object) -> dict[str, str]:
    """Asset path -> text content of a skill's definition."""
    assets = getattr(skill.definition, "assets", None) or {}
    out: dict[str, str] = {}
    for path, asset in assets.items():
        text = getattr(asset, "text_content", None) or getattr(asset, "raw_content", None)
        if isinstance(text, str):
            out[path] = text
    return out


@workflows.activity(
    name="r2-backup-skills",
    start_to_close_timeout=timedelta(seconds=120),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
)
async def r2_backup_skills(params: BackupSkillsInput) -> BackupSkillsResult:
    """Back up the configured Vibe skills to R2 as SKILL.md files, plus any assets.

    Objects land at ``<backup_prefix>/<destsubfolder>/<name>.md`` in ``destbucket`` —
    each run in its own ``bk/<ts>`` folder (``destbucket``/``destsubfolder`` from
    ``R2_ADDITIONAL``; legacy ``destfolder`` applies when ``destsubfolder`` is absent).
    Best-effort and secondary to the workbook copy: a missing or
    failing skill is recorded in ``failed`` and does not fail the run. A Mistral API + S3
    call, so it stays out of ``GITHUB_API_RATE_LIMIT``. Credentials never appear in the
    result or the logs.
    """
    import structlog

    logger = structlog.get_logger("workflows.r2_backup_skills")
    cfg = _r2_config()
    backup = _skills_backup_config(cfg)
    if backup is None:
        return BackupSkillsResult()
    bucket = backup["bucket"]
    folder = backup["folder"]
    r2 = _r2_client(cfg)
    skills = _skills_client()
    backed_up: list[str] = []
    failed: list[str] = []
    for name in backup["names"]:
        try:
            skill = await _fetch_skill(skills, name)
            if skill is None:
                failed.append(f"{name}:not_found")
                logger.warning("r2_backup_skills: skill not found", skill=name)
                continue
            if getattr(skill, "definition", None) is None:
                failed.append(f"{name}:no_definition")
                logger.warning("r2_backup_skills: skill returned without a definition", skill=name)
                continue
            key = f"{params.backup_prefix}/{folder}/{name}.md"
            r2.put_object(
                Bucket=bucket,
                Key=key,
                Body=_skill_to_markdown(skill).encode("utf-8"),
                ContentType="text/markdown",
            )
            for path, text in _skill_assets(skill).items():
                r2.put_object(
                    Bucket=bucket,
                    Key=f"{params.backup_prefix}/{folder}/{name}/assets/{path}",
                    Body=text.encode("utf-8"),
                    ContentType="text/plain",
                )
            backed_up.append(name)
            logger.info("r2_backup_skills: backed up", skill=name, bucket=bucket, key=key)
        except workflows.WorkflowError:
            raise
        except Exception as error:
            failed.append(f"{name}:{type(error).__name__}")
            logger.warning(
                "r2_backup_skills: backup failed",
                skill=name,
                bucket=bucket,
                error=type(error).__name__,
            )
    return BackupSkillsResult(backed_up=backed_up, failed=failed)


@workflows.workflow.define(name="sync-testlog-to-r2")
class SyncTestLogToR2:
    """Copy the current workbook (and configured skills) from GitHub/Vibe to R2."""

    @workflows.workflow.entrypoint
    async def run(self, data: SyncTestLogToR2Input) -> SyncTestLogToR2Output:
        import base64

        prefix = await r2_backup_prefix(BackupPrefixInput())
        prune = await r2_prune_backups(
            PruneBackupsInput(now_ts=prefix.prefix.removeprefix("bk/"))
        )
        state = await read_testlog(ReadTestLogInput())
        upload = await r2_upload_testlog(
            R2UploadInput(
                base64_content=state.base64_content,
                file_name=state.file_name,
                backup_prefix=prefix.prefix,
            )
        )
        backup = await r2_backup_skills(BackupSkillsInput(backup_prefix=prefix.prefix))
        return SyncTestLogToR2Output(
            file_name=state.file_name,
            blob_sha=state.blob_sha,
            size_bytes=len(base64.b64decode(state.base64_content)),
            r2_bucket=upload.bucket,
            r2_key=upload.key,
            r2_backup_prefix=prefix.prefix,
            skills_backed_up=backup.backed_up,
            skills_failed=backup.failed,
            pruned_folders=len(prune.deleted_folders),
            pruned_objects=prune.deleted_objects,
            prune_errors=prune.errors,
        )

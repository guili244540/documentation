"""Back up configured GitHub repo files and Vibe skills to Cloudflare R2 buckets.

Standalone sibling of ``download-testlog``: every run copies each file listed in the
``file`` section of ``R2_ADDITIONAL`` from the GitHub repository (same workspace
credential and rate limit as ``update-github-log``, reused via import), each skill
listed in the ``skill`` section, and each environment variable listed in the
``envvar``/``envvarnodisplay`` sections to R2, so the buckets always hold the last
committed versions. The run is independent of ``update-github-log``: start it on demand (or on
a schedule) whenever the R2 copies should be refreshed.

Configuration is worker env, read inside activities only (deterministic workflow):
``R2_ACCESS_KEY_ID``, ``R2_SECRET_ACCESS_KEY`` and ``R2_ENDPOINT_URL`` for the R2
connection (S3-compatible, boto3 ``put_object``, region ``auto``, SigV4, path-style
addressing), ``GITHUB_TOKEN``/``GITHUB_LOG_*`` for the GitHub reads, and
``R2_ADDITIONAL`` for what goes where::

    {"file":  {"origin": "gitrepo", "list": ["<repo path>", ...],
               "destbucket": "...", "destfolder": "bk", "destsubfolder": "files"},
     "skill": {"origin": "aiskill", "list": ["<skill name>", ...],
               "destbucket": "...", "destfolder": "bk", "destsubfolder": "skill"},
     "envvar": {"origin": "mistral workflows", "list": ["<env var>", ...],
               "destbucket": "...", "destfolder": "bk", "destsubfolder": "env"},
     "envvarnodisplay": {"origin": "mistral workflows", "list": ["<secret>", ...],
               "destbucket": "...", "destfolder": "bk", "destsubfolder": "env"}}

Each section is optional; ``destbucket`` is required per section, so the backups are
independent and may target different buckets and roots. ``destfolder`` is the backup
root (default ``bk``) and ``destsubfolder`` the folder inside the run's timestamped
folder (default none for files, ``skills`` for skills, ``env`` for env vars).
Duplicate list entries are backed up once (first occurrence wins), per section.
Unknown sections are ignored. Every run
writes under ``<destfolder>/<ts>``, where ``<ts>`` is the 14-digit UTC timestamp
``YYYYMMDDHHMISS`` minted once per run: files land at
``<destfolder>/<ts>/<destsubfolder>/<path>``, skills at
``<destfolder>/<ts>/<destsubfolder>/<name>.md`` (plus ``.../assets/``), and environment
variables at ``<destfolder>/<ts>/<destsubfolder>/<VARIABLE>`` — full value for
``envvar``, last 3 characters for ``envvarnodisplay``; a missing variable yields
``Not found`` and an empty one ``empty`` (full markers, also for secrets), and JSON
object/array values are pretty-printed. Each run keeps its own backup folder instead
of overwriting the previous one. Every run also prunes each configured root (see
``r2_prune_backups``): folders older than 1 year are deleted, folders older than 1
week survive only as the newest folder of their calendar month, and newer folders
are all kept. File, env var and skill backups are best-effort per item: a missing or
failing item is recorded in ``files_failed``/``envvars_failed``/``skills_failed``
and does not fail the run; configuration errors and GitHub auth errors are
non-retryable. Credentials and variable contents never appear in results or logs.

Run shape (deterministic workflow, side effects in activities)::

    r2_backup_timestamp  mint the run's ``<ts>`` (UTC clock read, inside an activity
                         so the workflow stays deterministic)
    r2_prune_backups     delete old ``<destfolder>/<ts>/`` folders per the retention
                         policy, for every distinct configured root (best-effort;
                         results reported in the output)
    r2_backup_files      GET each ``file.list`` path from GitHub and put_object it to
                         ``<destfolder>/<ts>/<destsubfolder>/<path>`` in
                         ``file.destbucket`` (per-file failures recorded)
    r2_backup_envvars    write each ``envvar``/``envvarnodisplay`` variable as one
                         object at ``<destfolder>/<ts>/<destsubfolder>/<VARIABLE>``
                         in the section's ``destbucket`` (per-variable failures
                         recorded)
    r2_backup_skills     back each ``skill.list`` skill up as
                         ``<destfolder>/<ts>/<destsubfolder>/<name>.md`` (SKILL.md
                         form, restorable via ``write_skill``) in ``skill.destbucket``
                         (per-skill failures recorded)
"""

from __future__ import annotations

import os
from datetime import timedelta

import mistralai.workflows as workflows
from pydantic import BaseModel, ConfigDict

from worker.workflows import update_github_log
from worker.workflows.update_github_log import GITHUB_API_RATE_LIMIT, XLSX_MEDIA_TYPE


class SyncTestLogToR2Input(BaseModel):
    """``sync-testlog-to-r2`` takes no business input; its configuration is worker env."""


class BackedUpFile(BaseModel):
    """One repo file copied to R2: where it came from and where it landed."""

    path: str
    bucket: str
    key: str
    blob_sha: str
    size_bytes: int


class BackedUpEnvVar(BaseModel):
    """One environment variable written to R2; ``note`` flags empty/missing values."""

    name: str
    bucket: str
    key: str
    note: str = ""


class SyncTestLogToR2Output(BaseModel):
    backup_ts: str
    files_backed_up: list[BackedUpFile] = []
    files_failed: list[str] = []
    envvars_backed_up: list[BackedUpEnvVar] = []
    envvars_failed: list[str] = []
    skills_backed_up: list[str] = []
    skills_failed: list[str] = []
    pruned_folders: int = 0
    pruned_objects: int = 0
    prune_errors: list[str] = []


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


def _backup_timestamp_now() -> str:
    """The run's 14-digit UTC timestamp ``YYYYMMDDHHMISS``. Tests monkeypatch this seam."""
    from datetime import UTC, datetime

    return datetime.now(UTC).strftime("%Y%m%d%H%M%S")


class BackupTimestampInput(BaseModel):
    """``r2-backup-timestamp`` takes no business input."""


class BackupTimestampResult(BaseModel):
    ts: str


@workflows.activity(
    name="r2-backup-timestamp",
    start_to_close_timeout=timedelta(seconds=10),
)
async def r2_backup_timestamp(params: BackupTimestampInput) -> BackupTimestampResult:
    """Mint the run's ``<ts>`` timestamp (UTC).

    A clock read, so it lives in an activity and the workflow stays deterministic: the
    workflow calls this once per run and passes ``ts`` to the prune, file and skill
    activities, so every object of the run lands in the same timestamped folder.
    """
    return BackupTimestampResult(ts=_backup_timestamp_now())


class PruneBackupsInput(BaseModel):
    """``r2-prune-backups`` takes the run's timestamp as ``now_ts`` (UTC, ``YYYYMMDDHHMISS``)."""

    now_ts: str


class PruneBackupsResult(BaseModel):
    deleted_folders: list[str] = []
    deleted_objects: int = 0
    errors: list[str] = []


_TS_FORMAT = "%Y%m%d%H%M%S"
_ONE_WEEK = timedelta(weeks=1)
_ONE_YEAR = timedelta(days=365)


def _parse_ts(ts: str) -> object:
    """Parse a 14-digit ``YYYYMMDDHHMISS`` folder name as an aware UTC datetime."""
    from datetime import UTC, datetime

    return datetime.strptime(ts, _TS_FORMAT).replace(tzinfo=UTC)


def _folders_to_delete(folder_ts: list[str], now_ts: str) -> list[str]:
    """Apply the retention policy to the timestamped backup subfolders of one root.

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
    """Prune old ``<root>/<ts>/`` backup folders in the configured R2 buckets.

    Every distinct ``(destfolder, destbucket)`` target of the ``R2_ADDITIONAL``
    sections is pruned in its own bucket (never guessed): list objects under
    ``<root>/``, group keys by their first path
    segment (the ``<ts>`` folder), and delete the folders selected by the retention
    policy — older than 1 year → all deleted; older than 1 week → only the newest
    folder of each calendar month is kept; newer → all kept. Segments that are not
    14-digit timestamps are left untouched. Best-effort: listing/deletion errors are
    collected in ``errors`` (root-qualified) and do not fail the run; missing
    configuration stays non-retryable. Deletion uses batched ``delete_objects``
    (1000 keys per call). Credentials never appear in the result or the logs.
    """
    import re

    import structlog

    logger = structlog.get_logger("workflows.r2_prune_backups")
    cfg = _r2_config()
    config = _backup_config()
    targets = sorted(
        {
            (section.root, section.bucket)
            for section in (config.file, config.skill, config.envvar, config.envvarnodisplay)
            if section is not None
        }
    )
    client = _r2_client(cfg)
    deleted_folders: list[str] = []
    deleted_objects = 0
    errors: list[str] = []
    for root, bucket in targets:
        prefix = root + "/"
        keys_by_folder: dict[str, list[str]] = {}
        try:
            token = None
            while True:
                list_kwargs: dict[str, str] = {"Bucket": bucket, "Prefix": prefix}
                if token is not None:
                    list_kwargs["ContinuationToken"] = token
                page = client.list_objects_v2(**list_kwargs)
                for obj in page.get("Contents") or []:
                    key = obj["Key"]
                    segment = key[len(prefix):].split("/", 1)[0]
                    if re.fullmatch(r"\d{14}", segment):
                        keys_by_folder.setdefault(segment, []).append(key)
                if not page.get("IsTruncated"):
                    break
                token = page.get("NextContinuationToken")
        except Exception as error:
            detail, _ = _r2_error_detail(error)
            logger.warning("r2_prune_backups: list failed", root=root, error=detail)
            errors.append(f"list:{root}:{detail}")
            continue
        for ts in _folders_to_delete(sorted(keys_by_folder), params.now_ts):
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
                        "r2_prune_backups: delete failed", root=root, folder=ts, error=detail
                    )
                    errors.append(f"delete:{root}/{ts}:{detail}")
                    folder_ok = False
                    continue
                deleted_objects += len(batch)
            if folder_ok:
                deleted_folders.append(f"{root}/{ts}")
    if deleted_folders:
        logger.info(
            "r2_prune_backups: pruned",
            folders=deleted_folders,
            objects=deleted_objects,
        )
    return PruneBackupsResult(
        deleted_folders=deleted_folders, deleted_objects=deleted_objects, errors=errors
    )


async def _fetch_github_file(
    cfg: dict[str, object], path: str
) -> tuple[bytes, str, str | None]:
    """GET one repo file through the GitHub contents API.

    Returns ``(content, blob_sha, None)`` on success and ``(b"", "", reason)`` on a
    per-file failure (recorded by the caller, does not fail the run). Auth/scope
    errors (401/403) raise non-retryable: they affect every file, not just this one.
    ``cfg`` is ``update_github_log._github_config()``; the HTTP client goes through
    its ``_github_async_client`` seam, which tests monkeypatch.
    """
    import base64

    import httpx

    url = f"/repos/{cfg['owner']}/{cfg['repo']}/contents/{path}"
    try:
        async with update_github_log._github_async_client(cfg) as client:
            response = await client.get(
                url,
                params={"ref": cfg["branch"]},
                headers=update_github_log._auth_headers(cfg),
            )
    except httpx.RequestError:
        return b"", "", "github_api_unavailable"
    if response.status_code == 401:
        raise workflows.WorkflowError("github_token_invalid_or_expired", non_retryable=True)
    if response.status_code == 403:
        raise workflows.WorkflowError(
            "github_forbidden_check_token_scopes", non_retryable=True
        )
    if response.status_code == 404:
        return b"", "", "not_found"
    if response.status_code != 200:
        return b"", "", f"github_http_{response.status_code}"
    try:
        body = response.json()
        content_b64: str = body["content"]
        blob_sha: str = body["sha"]
        if body.get("encoding") != "base64":
            raise ValueError("not base64")
        content = base64.b64decode(content_b64)
    except (ValueError, KeyError, TypeError):
        return b"", "", "unexpected_response"
    return content, blob_sha, None


class BackupFilesInput(BaseModel):
    """``r2-backup-files`` takes the run's timestamp; its configuration is worker env."""

    ts: str


class BackupFilesResult(BaseModel):
    backed_up: list[BackedUpFile] = []
    failed: list[str] = []


@workflows.activity(
    name="r2-backup-files",
    start_to_close_timeout=timedelta(seconds=120),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
    rate_limit=GITHUB_API_RATE_LIMIT,
)
async def r2_backup_files(params: BackupFilesInput) -> BackupFilesResult:
    """Back up every ``file.list`` repo file to R2, best-effort per file.

    Each path is GET from GitHub (owner/repo/branch/token from the shared
    ``update_github_log`` configuration) and put_object to
    ``<root>/<ts>/<subfolder>/<path>`` in the file section's ``destbucket``. A
    per-file failure (missing file, HTTP error, network, R2 error) is recorded in
    ``failed`` as ``<path>:<reason>`` and does not fail the run; GitHub auth errors
    and configuration errors raise non-retryable. A GitHub + S3 call, so it carries
    the shared ``GITHUB_API_RATE_LIMIT``. Credentials never appear in the result or
    the logs.
    """
    import structlog

    logger = structlog.get_logger("workflows.r2_backup_files")
    cfg = _r2_config()
    file_section = _backup_config().file
    if file_section is None:
        return BackupFilesResult()
    github = update_github_log._github_config()
    r2 = _r2_client(cfg)
    backed_up: list[BackedUpFile] = []
    failed: list[str] = []
    for path in file_section.names:
        content, blob_sha, reason = await _fetch_github_file(github, path)
        if reason is not None:
            failed.append(f"{path}:{reason}")
            logger.warning("r2_backup_files: fetch failed", path=path, reason=reason)
            continue
        key = _backup_key(file_section, params.ts, path)
        try:
            r2.put_object(
                Bucket=file_section.bucket,
                Key=key,
                Body=content,
                ContentType=_content_type(path),
            )
        except Exception as error:
            detail, _ = _r2_error_detail(error)
            failed.append(f"{path}:r2_upload_failed:{detail}")
            logger.warning("r2_backup_files: upload failed", path=path, error=detail)
            continue
        backed_up.append(
            BackedUpFile(
                path=path,
                bucket=file_section.bucket,
                key=key,
                blob_sha=blob_sha,
                size_bytes=len(content),
            )
        )
        logger.info("r2_backup_files: backed up", path=path, bucket=file_section.bucket, key=key)
    return BackupFilesResult(backed_up=backed_up, failed=failed)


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


class BackupEnvVarsInput(BaseModel):
    """``r2-backup-envvars`` takes the run's timestamp; its configuration is worker env."""

    ts: str


class BackupEnvVarsResult(BaseModel):
    backed_up: list[BackedUpEnvVar] = []
    failed: list[str] = []


@workflows.activity(
    name="r2-backup-envvars",
    start_to_close_timeout=timedelta(seconds=60),
    retry_policy_max_attempts=3,
    retry_policy_backoff_coefficient=2.0,
)
async def r2_backup_envvars(params: BackupEnvVarsInput) -> BackupEnvVarsResult:
    """Back up the ``envvar``/``envvarnodisplay`` variables to R2, best-effort each.

    Each variable becomes one object at ``<root>/<ts>/<subfolder>/<VARIABLE>`` in its
    section's ``destbucket`` (``text/plain``): full value for ``envvar``, last 3
    characters for ``envvarnodisplay``; missing → ``Not found``, empty → ``empty``.
    An R2 failure is recorded in ``failed`` as ``<name>:r2_upload_failed:<detail>``
    and does not fail the run; configuration errors raise non-retryable. Contents
    never appear in the result or the logs.
    """
    import structlog

    logger = structlog.get_logger("workflows.r2_backup_envvars")
    cfg = _r2_config()
    config = _backup_config()
    r2 = _r2_client(cfg)
    backed_up: list[BackedUpEnvVar] = []
    failed: list[str] = []
    for section, secret in ((config.envvar, False), (config.envvarnodisplay, True)):
        if section is None:
            continue
        for name in section.names:
            content, note = _envvar_content(name, secret)
            key = _backup_key(section, params.ts, name)
            try:
                r2.put_object(
                    Bucket=section.bucket,
                    Key=key,
                    Body=content.encode("utf-8"),
                    ContentType="text/plain",
                )
            except Exception as error:
                detail, _ = _r2_error_detail(error)
                failed.append(f"{name}:r2_upload_failed:{detail}")
                logger.warning(
                    "r2_backup_envvars: upload failed", variable=name, error=detail
                )
                continue
            backed_up.append(
                BackedUpEnvVar(name=name, bucket=section.bucket, key=key, note=note)
            )
            logger.info(
                "r2_backup_envvars: backed up",
                variable=name,
                bucket=section.bucket,
                key=key,
            )
    return BackupEnvVarsResult(backed_up=backed_up, failed=failed)


class BackupSkillsInput(BaseModel):
    """``r2-backup-skills`` takes the run's timestamp; its configuration is worker env."""

    ts: str


class BackupSkillsResult(BaseModel):
    backed_up: list[str] = []
    failed: list[str] = []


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

    Objects land at ``<root>/<ts>/<subfolder>/<name>.md`` in the skill section's
    ``destbucket`` — each run in its own timestamped folder. Best-effort and secondary
    to the file backup: a missing or failing skill is recorded in ``failed`` and does
    not fail the run. A Mistral API + S3 call. Credentials never appear in the result
    or the logs.
    """
    import structlog

    logger = structlog.get_logger("workflows.r2_backup_skills")
    cfg = _r2_config()
    skill_section = _backup_config().skill
    if skill_section is None:
        return BackupSkillsResult()
    r2 = _r2_client(cfg)
    skills = _skills_client()
    backed_up: list[str] = []
    failed: list[str] = []
    for name in skill_section.names:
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
            key = _backup_key(skill_section, params.ts, f"{name}.md")
            r2.put_object(
                Bucket=skill_section.bucket,
                Key=key,
                Body=_skill_to_markdown(skill).encode("utf-8"),
                ContentType="text/markdown",
            )
            for path, text in _skill_assets(skill).items():
                r2.put_object(
                    Bucket=skill_section.bucket,
                    Key=_backup_key(skill_section, params.ts, f"{name}/assets/{path}"),
                    Body=text.encode("utf-8"),
                    ContentType="text/plain",
                )
            backed_up.append(name)
            logger.info(
                "r2_backup_skills: backed up", skill=name, bucket=skill_section.bucket, key=key
            )
        except workflows.WorkflowError:
            raise
        except Exception as error:
            failed.append(f"{name}:{type(error).__name__}")
            logger.warning(
                "r2_backup_skills: backup failed",
                skill=name,
                bucket=skill_section.bucket,
                error=type(error).__name__,
            )
    return BackupSkillsResult(backed_up=backed_up, failed=failed)


@workflows.workflow.define(name="sync-testlog-to-r2")
class SyncTestLogToR2:
    """Back up the configured repo files, environment variables and Vibe skills to R2."""

    @workflows.workflow.entrypoint
    async def run(self, data: SyncTestLogToR2Input) -> SyncTestLogToR2Output:
        timestamp = await r2_backup_timestamp(BackupTimestampInput())
        prune = await r2_prune_backups(PruneBackupsInput(now_ts=timestamp.ts))
        files = await r2_backup_files(BackupFilesInput(ts=timestamp.ts))
        envvars = await r2_backup_envvars(BackupEnvVarsInput(ts=timestamp.ts))
        skills = await r2_backup_skills(BackupSkillsInput(ts=timestamp.ts))
        return SyncTestLogToR2Output(
            backup_ts=timestamp.ts,
            files_backed_up=files.backed_up,
            files_failed=files.failed,
            envvars_backed_up=envvars.backed_up,
            envvars_failed=envvars.failed,
            skills_backed_up=skills.backed_up,
            skills_failed=skills.failed,
            pruned_folders=len(prune.deleted_folders),
            pruned_objects=prune.deleted_objects,
            prune_errors=prune.errors,
        )

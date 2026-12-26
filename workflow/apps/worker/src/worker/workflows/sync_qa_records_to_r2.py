"""Back up configured GitHub repo files, env vars and Vibe skills to Cloudflare R2.

Standalone sibling of ``update-github-log``: every run copies each item listed in the
``R2_ADDITIONAL`` env var (``file``/``skill``/``envvar``/``envvarnodisplay`` sections)
into the run's timestamped folder ``<destfolder>/<ts>/`` in the configured R2 buckets,
and prunes old folders per the retention policy. The full configuration, layout and
output reference lives in the repository README (``sync-testlog-to-r2`` section);
shared R2 plumbing is in ``r2_common.py`` and retention pruning in ``r2_prune.py``.

Run shape (deterministic workflow, side effects in activities):
``r2_backup_timestamp`` → ``r2_prune_backups`` → ``r2_backup_files`` →
``r2_backup_envvars`` → ``r2_backup_skills``. Credentials and variable contents never
appear in results or logs.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import mistralai.workflows as workflows
from pydantic import BaseModel

from worker.workflows import update_qa_records
from worker.workflows.r2_common import (
    _backup_key,
    _content_type,
    _envvar_content,
    _r2_context,
    _upload_object,
)
from worker.workflows.r2_skills import (
    _fetch_skill,
    _skill_assets,
    _skill_to_markdown,
    _skills_client,
)
from worker.workflows.r2_prune import PruneBackupsInput, r2_prune_backups
from worker.workflows.update_qa_records import GITHUB_API_RATE_LIMIT


class SyncQaRecordsToR2Input(BaseModel):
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


class SyncQaRecordsToR2Output(BaseModel):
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


def _backup_timestamp_now() -> str:
    """The run's 14-digit UTC timestamp ``YYYYMMDDHHMISS``. Tests monkeypatch this seam."""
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


async def _fetch_github_file(
    cfg: dict[str, object], path: str
) -> tuple[bytes, str, str | None]:
    """GET one repo file through the GitHub contents API.

    Returns ``(content, blob_sha, None)`` on success and ``(b"", "", reason)`` on a
    per-file failure (recorded by the caller, does not fail the run). Auth/scope
    errors (401/403) raise non-retryable: they affect every file, not just this one.
    ``cfg`` is ``update_qa_records._github_config()``; the HTTP client goes through
    its ``_github_async_client`` seam, which tests monkeypatch.
    """
    import base64

    import httpx

    url = f"/repos/{cfg['owner']}/{cfg['repo']}/contents/{path}"
    try:
        async with update_qa_records._github_async_client(cfg) as client:
            response = await client.get(
                url,
                params={"ref": cfg["branch"]},
                headers=update_qa_records._auth_headers(cfg),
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
    ``update_qa_records`` configuration) and put_object to
    ``<root>/<ts>/<subfolder>/<path>`` in the file section's ``destbucket``. A
    per-file failure (missing file, HTTP error, network, R2 error) is recorded in
    ``failed`` as ``<path>:<reason>`` and does not fail the run; GitHub auth errors
    and configuration errors raise non-retryable. A GitHub + S3 call, so it carries
    the shared ``GITHUB_API_RATE_LIMIT``. Credentials never appear in the result or
    the logs.
    """
    config, r2, logger = _r2_context("workflows.r2_backup_files")
    file_section = config.file
    if file_section is None:
        return BackupFilesResult()
    github = update_qa_records._github_config()
    backed_up: list[BackedUpFile] = []
    failed: list[str] = []
    for path in file_section.names:
        content, blob_sha, reason = await _fetch_github_file(github, path)
        if reason is not None:
            failed.append(f"{path}:{reason}")
            logger.warning("r2_backup_files: fetch failed", path=path, reason=reason)
            continue
        key = _backup_key(file_section, params.ts, path)
        detail = _upload_object(r2, file_section.bucket, key, content, _content_type(path))
        if detail is not None:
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
    config, r2, logger = _r2_context("workflows.r2_backup_envvars")
    backed_up: list[BackedUpEnvVar] = []
    failed: list[str] = []
    for section, secret in ((config.envvar, False), (config.envvarnodisplay, True)):
        if section is None:
            continue
        for name in section.names:
            content, note = _envvar_content(name, secret)
            key = _backup_key(section, params.ts, name)
            detail = _upload_object(
                r2, section.bucket, key, content.encode("utf-8"), "text/plain"
            )
            if detail is not None:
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
    config, r2, logger = _r2_context("workflows.r2_backup_skills")
    skill_section = config.skill
    if skill_section is None:
        return BackupSkillsResult()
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
class SyncQaRecordsToR2:
    """Back up the configured repo files, environment variables and Vibe skills to R2."""

    @workflows.workflow.entrypoint
    async def run(self, data: SyncQaRecordsToR2Input) -> SyncQaRecordsToR2Output:
        timestamp = await r2_backup_timestamp(BackupTimestampInput())
        prune = await r2_prune_backups(PruneBackupsInput(now_ts=timestamp.ts))
        files = await r2_backup_files(BackupFilesInput(ts=timestamp.ts))
        envvars = await r2_backup_envvars(BackupEnvVarsInput(ts=timestamp.ts))
        skills = await r2_backup_skills(BackupSkillsInput(ts=timestamp.ts))
        return SyncQaRecordsToR2Output(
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

"""``r2-prune-backups``: retention pruning of old timestamped backup folders in R2."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import mistralai.workflows as workflows
from pydantic import BaseModel

from worker.workflows.r2_common import _r2_context, _r2_error_detail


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


def _parse_ts(ts: str) -> datetime:
    """Parse a 14-digit ``YYYYMMDDHHMISS`` folder name as an aware UTC datetime."""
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

    config, client, logger = _r2_context("workflows.r2_prune_backups")
    targets = sorted(
        {
            (section.root, section.bucket)
            for section in (config.file, config.skill, config.envvar, config.envvarnodisplay)
            if section is not None
        }
    )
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

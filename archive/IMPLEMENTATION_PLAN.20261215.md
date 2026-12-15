# IMPLEMENTATION PLAN — `bk/<ts>/` layout + retention pruning for sync-testlog-to-r2

1. `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`
   - `_backup_prefix_now()`: return `"bk/" + datetime.now(UTC).strftime("%Y%m%d%H%M%S")`
     (was `"bk" + ...`); tests monkeypatch this seam.
   - `r2_backup_prefix` activity: unchanged shape, now returns the `bk/<ts>` prefix;
     the workflow still calls it first and passes the value to every other activity.
   - `r2_upload_testlog`: key construction unchanged
     (`cfg["object_key"] or f"{params.backup_prefix}/{params.file_name}"`) — it now
     yields `bk/<ts>/<file name>` automatically; `R2_OBJECT_KEY` stays verbatim.
   - `r2_backup_skills`: keys unchanged in form
     (`f"{params.backup_prefix}/{folder}/{name}.md"` and `.../assets/{path}`), now
     yielding `bk/<ts>/<destfolder>/...`.
   - New models `PruneBackupsInput(now_ts: str)` / `PruneBackupsResult(deleted_folders,
     deleted_objects, kept_folders, errors: list[str])`.
   - New activity `r2-prune-backups`:
     - `_r2_config()` / `_r2_client()` reused; bucket = `R2_BUCKET_NAME`.
     - Paginate `list_objects_v2(Bucket, Prefix="bk/")`; group keys by first path
       segment; skip segments not matching `^\d{14}$`.
     - Parse each segment as UTC `YYYYMMDDHHMISS`; compare against `now_ts`:
       older than 1 year → delete; older than 1 week and not the max `<ts>` of its
       `YYYYMM` month → delete; otherwise keep.
     - Delete with `delete_objects` in batches of 1000 (fall back to individual
       `delete_object`); wrap per-call errors into `errors` and continue.
     - Retry policy like the other R2 activities (3 attempts, backoff 2.0); R2
       config errors stay non-retryable.
   - `SyncTestLogToR2Output`: add `pruned_folders: int`, `pruned_objects: int`,
     `prune_errors: list[str] = []`.
   - `SyncTestLogToR2.run`: `prefix = await r2_backup_prefix(...)` →
     `prune = await r2_prune_backups(PruneBackupsInput(now_ts=<ts digits>))` →
     `read_testlog` → `r2_upload_testlog` → `r2_backup_skills`; fill the new output
     fields. `<ts digits>` = the 14 digits of the minted prefix
     (`prefix.prefix.removeprefix("bk/")`).
   - Update the module docstring run-shape and key-layout paragraphs (`bk<ts>/` →
     `bk/<ts>/`, plus the pruning step).
2. `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`
   - `PREFIX` becomes `bk20261212221500` → `bk/20261212221500`; update all key
     assertions (`{PREFIX}/...` keeps working); prefix-format test becomes
     `^bk/\d{14}$`.
   - `FakeR2` gains `list_objects_v2` (paginated, in-memory) and `delete_objects` /
     `delete_object` recording deletions.
   - New prune tests: >1 year deleted; 1 week–1 year reduced to newest per calendar
     month; ≤ 1 week all kept; non-timestamp segments untouched; current run folder
     never deleted; delete/list failure recorded in `errors` without raising;
     `R2_OBJECT_KEY` still verbatim.
   - Workflow-level test asserts the new output fields and that pruning ran before
     the uploads.
3. `README.md`
   - Update the `sync-testlog-to-r2` paragraph: `bk<ts>/...` → `bk/<ts>/...`, add
     the `r2-prune-backups` step and the retention policy (≤ 1 week all kept;
     1 week–1 year newest per month kept; > 1 year deleted).
   - Update the test-matrix rows for the changed/new tests.
   - Env-var table unchanged (no new env var).
4. Verify: `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker -q`.
5. Wrap-up (after implementation): move `SPEC.md` / `IMPLEMENTATION_PLAN.md` to
   `archive/SPEC.<yyyymmdd>i.md` / `archive/IMPLEMENTATION_PLAN.<yyyymmdd>i.md`;
   commit and push `filesR2`.

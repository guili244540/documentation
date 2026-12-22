# IMPLEMENTATION PLAN — config-driven roots, multi-file backup, per-section buckets

Reference: `SPEC.md` (decisions owner-approved 2026-12-22). Branch: `codeClean`.

## 1. `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py` (major rework)

- **Config:** new `BackupSection` model (names/bucket/root/subfolder) and
  `_backup_config()` parsing `R2_ADDITIONAL` into (file, skill) sections —
  required env, per-section origin/list/destbucket validation, root default `bk`,
  subfolder defaults `""` (file) / `"skills"` (skill). Replaces
  `_skills_backup_config`. `_r2_config` drops `R2_BUCKET_NAME` and `R2_OBJECT_KEY`.
- **Keys:** `_backup_key(section, ts, name)` builds `<root>/<ts>/<subfolder>/<name>`
  (subfolder omitted when empty).
- **Timestamp:** `r2-backup-prefix` → `r2-backup-timestamp` activity returning the
  bare 14-digit `ts` (`_backup_timestamp_now` seam).
- **Files:** new `r2-backup-files` activity — per `file.list` path, GET via
  `update_github_log` imports (`_github_config`, `_github_async_client` seam,
  `_auth_headers`, `GITHUB_API_RATE_LIMIT`), PUT to R2; per-file failures recorded
  (`_fetch_github_file` helper), 401/403 raise non-retryable; static content-type
  map (`_content_type`). Replaces `r2-upload-testlog` + the `read_testlog` step.
- **Skills:** `r2-backup-skills` takes `ts`, root/bucket/subfolder from the skill
  section; serialization helpers unchanged.
- **Prune:** `r2-prune-backups` iterates distinct config roots, root-qualified
  `deleted_folders`/`errors`; retention logic `_folders_to_delete` unchanged.
- **Output/workflow:** new `BackedUpFile` model and `SyncTestLogToR2Output`
  (`backup_ts`, `files_backed_up`, `files_failed`, skills/prune fields); run shape
  timestamp → prune → files → skills. Module docstring rewritten (no hardcoded
  workbook name).

## 2. `workflow/apps/worker/tests/test_sync_testlog_to_r2.py` (major rework)

- Multi-file `FakeGitHubFiles` (path → content/sha) patching the same
  `_github_async_client` seam; `R2_ENV` without `R2_BUCKET_NAME`; default
  `R2_ADDITIONAL` in `install_fake_r2`; timestamp seam returns `NOW_TS`.
- Rewrite upload/prefix/object-key tests into file-backup tests (multi-file keys,
  content types, per-file failure recording, auth non-retryable, missing config);
  delete the `R2_OBJECT_KEY` and legacy-`destfolder`-as-subfolder tests; add
  root-override, defaults, missing-destbucket, file-origin/list, distinct-roots
  prune tests; update skill/workflow/prune tests to the new config and output.

## 3. Verification (from `workflow/`)

- `bash tools/uv.sh run --all-packages pytest apps/worker -q`
- semgrep via the `worker:semgrep` target command (nx not installed in sandbox).

## 4. `README.md` (sync per root AGENTS.md)

- Rewrite the `sync-testlog-to-r2` paragraph: two-section `R2_ADDITIONAL` example,
  `<destfolder>/<ts>/<destsubfolder>/...` key layout, new output fields, per-file
  best-effort, roots pruning.
- Deployment section: remove the `R2_BUCKET_NAME` row and its secret from the
  env table/steps (`R2_OBJECT_KEY` was never documented).
- Test table: rework sync rows, refresh the passing-test count.

## 5. Archive

- Move `SPEC.md` → `archive/SPEC.20261222b.md` and `IMPLEMENTATION_PLAN.md` →
  `archive/IMPLEMENTATION_PLAN.20261222b.md` (`20261222` already used).

# IMPLEMENTATION PLAN — `destsubfolder` support in `R2_ADDITIONAL`

Reference: `SPEC.md` (same directory). Branch: `codeClean`.

## 1. `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`

- `_skills_backup_config`: resolve the subfolder as `destsubfolder` → legacy
  `destfolder` → `"skills"`; update the docstring (expected shape, fallback order,
  `destfolder` reserved for a future configurable root while `bk/` stays hardcoded).
- Update the three docstrings that describe the key layout with `destfolder`:
  module docstring (two mentions: intro paragraph and run-shape `r2-backup-skills`
  entry) and `r2_backup_skills` docstring — now `bk/<ts>/<destsubfolder>/<name>.md`.

## 2. `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`

- `BACKUP_ENV`: switch to the new format (`destfolder: "bk"`,
  `destsubfolder: "skill"`); existing key assertions (`{PREFIX}/skill/...`) stay
  unchanged, proving the new config yields the same layout.
- Add `test_legacy_destfolder_used_when_no_destsubfolder`: old-format config
  (`destfolder: "skill"` only) still yields `{PREFIX}/skill/<name>.md`.
- `test_unknown_skill_is_recorded_as_failed`: switch its inline config to the new
  format (legacy path is covered by the dedicated test).
- `test_destbucket_falls_back_to_r2_bucket`: unchanged (neither folder key set →
  default `skills`).

## 3. Verification (from `workflow/`)

- `bash tools/uv.sh run --all-packages pytest apps/worker -q`
- `nx run worker:semgrep`

## 4. `README.md` (sync per root AGENTS.md)

- `r2-backup-skills` description: new `R2_ADDITIONAL` example
  (`destfolder: "bk"`, `destsubfolder: "skill"`), key layout
  `bk/<ts>/<destsubfolder>/<name>.md`, one clause on the legacy `destfolder`
  fallback.
- Test table: update row 40 wording (missing `destbucket`/`destsubfolder`), append
  a row for the new legacy-fallback test, refresh the passing-test count.

## 5. Archive

- Move `SPEC.md` → `archive/SPEC.20261222.md` and `IMPLEMENTATION_PLAN.md` →
  `archive/IMPLEMENTATION_PLAN.20261222.md` once the work is done.

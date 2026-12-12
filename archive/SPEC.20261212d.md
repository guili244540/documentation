# SPEC — Rename `R2_DATA_TO_BACKUP` to `R2_ADDITIONAL`

- **Status:** done, 2026-12-12
- **Branch:** `filesR2` (PR #5)
- **Scope:** `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`,
  `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`, `workflow/.env.example`,
  `README.md`, Vibe skill `sync-testlog-to-r2`

## 1. Problem

The owner prefers the env var that configures the additional (skills) backup to be named
`R2_ADDITIONAL` instead of `R2_DATA_TO_BACKUP`.

## 2. Requirements

- Every occurrence of the env var name is renamed: code, tests, `.env.example`, README,
  Vibe skill. The error codes tied to the var rename too (`r2_additional_not_json`,
  `r2_additional_not_an_object`); `r2_backup_origin_unsupported` and
  `r2_backup_skill_list_invalid` keep their names. The workspace secret name in the
  README mapping becomes `r2_additional`.
- Archived SPEC/PLAN files (historical records) are left unchanged.
- Behavior is identical; full worker suite passes.

## 3. Acceptance criteria

- No `R2_DATA_TO_BACKUP`/`r2_data_to_backup` references remain outside `archive/`.
- `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker -q` → 46 passed.
- Vibe skill `sync-testlog-to-r2` published as a new version with the new name.

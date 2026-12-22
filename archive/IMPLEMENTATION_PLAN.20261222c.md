# IMPLEMENTATION PLAN — envvar backup sections for sync-testlog-to-r2

Reference: `SPEC.md` (decisions owner-approved 2026-12-22). Branch: `codeClean`.

## 1. `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`

- **Config:** new `BackupConfig` model (file/skill/envvar/envvarnodisplay optional
  sections); `_backup_config()` returns it, parsing the two new sections with origin
  `"mistral workflows"` and default subfolder `env`; at-least-one-section check
  covers all four. `_backup_section` dedups `names` (first occurrence wins).
- **Envvar backup:** new `BackedUpEnvVar` model (`name`, `bucket`, `key`, `note`),
  `_envvar_content(name, secret)` → `(content, note)` implementing value / last-3 /
  `Not found` / `empty`, `_pretty_json` (object/array only, indent 2), and the
  `r2-backup-envvars` activity (best-effort per variable, `text/plain`).
- **Output/workflow:** `SyncTestLogToR2Output` gains `envvars_backed_up` /
  `envvars_failed`; run shape timestamp → prune → files → envvars → skills.
- **Callers:** prune targets collected from all four sections; files/skills
  activities read `config.file` / `config.skill`.
- **Docstrings:** module docstring documents the new sections, content rules and
  run shape.

## 2. `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`

- New envvar tests: full values, last-3 truncation, `Not found`/`empty` markers
  (also for secrets), JSON pretty-print vs raw, dedup (skill + envvar), absent
  sections, per-variable R2 failure, invalid envvar origin.
- Workflow test with all four sections + `cfudatabase` present (ignored), asserting
  envvar keys/content and no secret material in the result; `start_and_run`
  registers `r2_backup_envvars`.

## 3. Verification (from `workflow/`)

- `bash tools/uv.sh run --all-packages pytest apps/worker -q`
- semgrep via the `worker:semgrep` target command.

## 4. `README.md` (sync per root AGENTS.md)

- Sync bullet: envvar sections, content rules (full / last-3 / markers / pretty
  JSON), dedup, new output fields, run shape.
- Test table: append new rows; refresh the passing-test count.

## 5. Archive

- Move `SPEC.md` → `archive/SPEC.20261222c.md` and `IMPLEMENTATION_PLAN.md` →
  `archive/IMPLEMENTATION_PLAN.20261222c.md` (`20261222` and `20261222b` used).

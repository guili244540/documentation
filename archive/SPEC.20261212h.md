# SPEC — Timestamped backup folders (bkYYYYMMDDHHMISS) for sync-testlog-to-r2

- **Status:** done, 2026-12-12 (implemented; decision D2 = option A: explicit `R2_OBJECT_KEY` verbatim, no prefix)
- **Branch:** `filesR2`
- **Scope:** `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`,
  `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`, `README.md`

## 1. Problem

`sync-testlog-to-r2` writes every run to fixed object keys in the `docs` bucket:

- `docs/Response Repository Matrix.xlsx` (fixed key `R2_OBJECT_KEY`, default: the file name)
- `docs/skill/<name>.md` and `docs/skill/<name>/assets/<path>` (from `R2_ADDITIONAL`,
  `destfolder` default `skills`)

Each run overwrites the previous one, so the bucket keeps only the last version and no
backup history exists.

## 2. Requirements

- **R1.** Every run stores its files under a timestamped prefix `bkYYYYMMDDHHMISS`
  (UTC; year, month, day, hours, minutes, seconds — 14 digits), producing keys:
  - `docs/bkYYYYMMDDHHMISS/Response Repository Matrix.xlsx`
  - `docs/bkYYYYMMDDHHMISS/skill/<name>.md` and `docs/bkYYYYMMDDHHMISS/skill/<name>/assets/<path>`
    (i.e. `<prefix>/<destfolder>/...` — the `destfolder` from `R2_ADDITIONAL`, default
    `skills`, sits *inside* the prefix)
- **R2.** One prefix per run: the workbook upload and all skill backups of a single run
  share the same `bkYYYYMMDDHHMISS` value.
- **R3.** The timestamp is generated **inside an activity**, never in workflow code:
  deterministic workflow code must not call `datetime.now()` or read the environment
  (same rule as the existing `R2_*` config reads). The workflow passes the prefix to the
  upload/backup activities as input.
- **R4.** The workflow output reports the prefix and the full keys actually written
  (`r2_key` becomes `bk<ts>/<file_name>`; new field for the prefix).
- **R5.** Existing behavior is otherwise preserved: retry policy, non-retryable config
  errors, best-effort skills (`skills_backed_up` / `skills_failed`), no credentials in
  results or logs, `R2_OBJECT_KEY` override semantics (see decision D2).
- **R6.** Tests cover the new layout; `README.md` is updated to match (run shape,
  key layout, test matrix).

## 3. Decisions

- **D1 — where the timestamp comes from.** Recommended: a new tiny activity
  (e.g. `r2-backup-prefix`) that returns the `bkYYYYMMDDHHMISS` string once per run; the
  workflow calls it first and passes the value to `r2_upload_testlog` and
  `r2_backup_skills` as a new input field. Alternative considered: compute the prefix inside
  `r2_upload_testlog` and return it in `R2UploadResult` — rejected because an activity
  retry would mint a new prefix per attempt, breaking R2.
- **D2 — `R2_OBJECT_KEY` override (OPEN, owner to confirm).** Option A (recommended):
  an explicit `R2_OBJECT_KEY` is still used **verbatim** (no prefix) as an escape hatch;
  only the default key becomes `bk<ts>/<file_name>`. Option B: the prefix is always
  applied (`bk<ts>/<R2_OBJECT_KEY>`). Option A preserves today's override behavior.
- **D3 — timezone.** UTC (`datetime.now(UTC)`), formatted `%Y%m%d%H%M%S`.
- **D4 — skills folder.** `destfolder` keeps its current meaning and default (`skills`);
  the prefix is prepended: `bk<ts>/<destfolder>/<name>.md`. No config change needed for
  the requested `.../skill/...` layout — that comes from `destfolder: "skill"`.

## 4. Acceptance criteria

- `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker -q` passes,
  including new tests asserting: prefix matches `^bk\d{14}$`; workbook key is
  `bk<ts>/<file_name>`; skill keys are `bk<ts>/<destfolder>/<name>.md` (+ assets);
  one run uses a single prefix across both activities; `R2_OBJECT_KEY` behaves per D2;
  workflow output exposes the prefix and full key.
- `README.md` describes the timestamped layout.

# SPEC — `bk/<ts>/` layout + retention pruning for sync-testlog-to-r2

- **Status:** proposed, 2026-12-15 (awaiting owner approval before implementation)
- **Branch:** `filesR2` (in sync with `main` at 84cde15)
- **Scope:** `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`,
  `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`, `README.md`

## 1. Problem

Today every run of `sync-testlog-to-r2` writes under its own prefix
`bkYYYYMMDDHHMISS` (keys `bk<ts>/<file name>`, `bk<ts>/<destfolder>/<name>.md`,
`bk<ts>/<destfolder>/<name>/assets/<path>`). Two issues:

1. The `bk` literal is glued to the timestamp, so all backup folders are flat
   siblings at the bucket root; the owner prefers a single top-level `bk/` folder
   holding one subfolder per run: `bk/<ts>/...`.
2. Nothing ever deletes old backups, so the bucket grows forever.

## 2. Requirements

- **R1 — new layout.** Every run stores its files under `bk/<ts>/`, where `<ts>`
  is the 14-digit UTC timestamp `YYYYMMDDHHMISS`:
  - `docs/bk/<ts>/Response Repository Matrix.xlsx`
  - `docs/bk/<ts>/<destfolder>/<name>.md` and
    `docs/bk/<ts>/<destfolder>/<name>/assets/<path>`
  The run's backup prefix string becomes `bk/<ts>` (the `r2-backup-prefix`
  activity returns `bk/` + the 14 digits), so key construction stays
  `f"{backup_prefix}/{file_name}"` etc. — only the minted value changes.
- **R2 — `R2_OBJECT_KEY` unchanged.** An explicit `R2_OBJECT_KEY` is still used
  verbatim, with no `bk/` prefix (escape hatch preserved from the previous spec).
- **R3 — one prefix per run.** Workbook upload and all skill backups of a single
  run share the same `bk/<ts>` value; the timestamp is still minted inside the
  `r2-backup-prefix` activity (deterministic workflow, no clock read in workflow
  code) and passed to the other activities as input.
- **R4 — retention pruning on every run.** A new activity `r2-prune-backups`
  runs once per run and prunes the `bk/` folder:
  - **R4a (hard cutoff, 1 year):** every `bk/<ts>/` folder (all its objects,
    recursively) whose timestamp is older than 1 year is deleted, unconditionally.
  - **R4b (granular, 1 week + monthly snapshots):** every `bk/<ts>/` folder older
    than 1 week is deleted **except the newest folder of each calendar month**
    (`YYYY-MM`, by `<ts>`), which is kept.
  - Net effect: folders ≤ 1 week old are all kept; folders between 1 week and
    1 year old survive only as the latest-per-month snapshot; folders older than
    1 year are gone.
  - `<ts>` folder names are parsed as `YYYYMMDDHHMISS` UTC; any first-level
    segment under `bk/` that does not match the 14-digit format is left untouched.
  - "Now" is the run's own timestamp (the value minted by `r2-backup-prefix` and
    passed into the prune activity as input), so the workflow stays deterministic
    and the just-minted `bk/<ts>/` can never be pruned by its own run.
- **R5 — ordering.** Run shape: `r2-backup-prefix` → `r2-prune-backups` →
  `read_testlog` → `r2-upload-testlog` → `r2-backup-skills`. Pruning happens
  before the uploads of the same run.
- **R6 — reporting.** The workflow output gains pruning fields: number of folders
  deleted, number of objects deleted, and per-folder detail (or error reasons).
  Pruning is best-effort: an R2 error while listing/deleting is logged and
  reported in the output but does not fail the run (the workbook copy remains the
  run's primary purpose); configuration errors (missing `R2_*` env) remain
  non-retryable as today.
- **R7 — preserved behavior.** Retry policies, non-retryable config errors,
  best-effort skills (`skills_backed_up` / `skills_failed`), no credentials in
  results or logs, and the existing `r2_key` / `r2_backup_prefix` output fields
  (now carrying the `bk/<ts>/...` values).
- **R8.** Tests cover the new layout and the pruning rules; `README.md` is updated
  to match (run shape, key layout, retention policy, test matrix).

## 3. Decisions

- **D1 — folder name is the bare timestamp.** `bk/<ts>` where `<ts>` =
  `YYYYMMDDHHMISS`; the `bk` literal lives in the top-level folder name, not in
  the per-run subfolder. The minted prefix string is `bk/<ts>`.
- **D2 — pruning mechanism.** New activity `r2-prune-backups` (name
  `r2-prune-backups`) that paginates `list_objects_v2` under prefix `bk/`,
  groups objects by first path segment, applies R4a/R4b, and deletes via batched
  `delete_objects` (falling back to per-object deletes). It takes the run's
  timestamp as input (`now_ts`) — no clock read needed inside beyond what the
  workflow already minted.
- **D3 — pruning failure semantics.** Best-effort with reporting (R6), unlike
  the workbook upload which fails the run. Rationale: a prune error must not
  block the actual backup; the next run retries pruning anyway.
- **D4 — month grouping.** Calendar month of `<ts>` in UTC (`ts[:6]` =
  `YYYYMM`); "newest folder of the month" = max `<ts>` within that month.
- **D5 — timezone.** UTC throughout, consistent with the existing prefix minting.

## 4. Acceptance criteria

- `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker -q` passes,
  including new tests asserting:
  - prefix matches `^bk/\d{14}$`; workbook key is `bk/<ts>/<file_name>`; skill keys
    are `bk/<ts>/<destfolder>/<name>.md` (+ `.../assets/<path>`);
  - one run uses a single `bk/<ts>/` across workbook and skills;
  - `R2_OBJECT_KEY` is still used verbatim without any prefix;
  - pruning: folders older than 1 year are all deleted; folders between 1 week and
    1 year are reduced to the newest per calendar month; folders ≤ 1 week are all
    kept; non-timestamp segments under `bk/` are untouched; the current run's
    folder is never deleted; prune failures are reported, not raised;
  - workflow output exposes the new pruning fields.
- `README.md` describes the `bk/<ts>/` layout and the retention policy.

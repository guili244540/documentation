# SPEC — `envvar` / `envvarnodisplay` backup sections for sync-testlog-to-r2

- **Status:** proposed 2026-12-22, decisions owner-approved (Q1–Q4 below)
- **Branch:** `codeClean`
- **Scope:** `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`,
  `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`, `README.md`

## 1. Problem

The owner's `R2_ADDITIONAL` gains two new sections (origin `"mistral workflows"`):
`envvar` (non-secret variables, full value) and `envvarnodisplay` (secrets, last 3
characters only). Each variable must be backed up as one R2 object named after the
variable. The `skill.list` now contains a duplicate (`update-github-log` twice), and
a `cfudatabase` section must be ignored for now.

## 2. Requirements

- **R1 — envvar backup.** New `r2-backup-envvars` activity handling both sections,
  each with its own `destbucket`/`destfolder`/`destsubfolder`. Per variable, one
  object at `<root>/<ts>/<subfolder>/<VARIABLE_NAME>`, content `text/plain`, in the
  section's `destbucket`. `envvar`: full value; `envvarnodisplay`: last 3 characters.
  Values read from the worker environment inside the activity (no GitHub involved).
- **R2 — markers.** Missing variable → content `Not found`; empty variable → content
  `empty`. Markers are written in full, even for secrets (only real values are
  truncated).
- **R3 — JSON pretty-print.** `envvar` values that parse as a JSON object or array
  are pretty-printed (indent 2) — e.g. `R2_ADDITIONAL` itself. Other values stay
  raw; secrets are never pretty-printed.
- **R4 — dedup.** Duplicate entries within each section's list are skipped (first
  occurrence wins), for file, skill and envvar sections alike.
- **R5 — unchanged/ignored.** `file` and `skill` treatment unchanged. Unknown
  sections (`cfudatabase`) silently ignored. The at-least-one-section check now
  covers all four sections.
- **R6 — output.** New `envvars_backed_up` (entries: `name`, `bucket`, `key`,
  `note`) and `envvars_failed` (`<name>:<reason>`); `note` is `""`, `empty` or
  `Not found`. File/skill output fields unchanged.
- **R7 — pruning.** Prune targets include the envvar sections' `(root, bucket)`.
- **R8 — secret hygiene.** No secret material in results or logs: only variable
  names, keys and failure reasons; truncated content goes only to R2.
- **R9 — tests + README**; SPEC/PLAN archived as `20261222c`.

## 3. Decisions (owner-approved 2026-12-22)

- **Q1 — dedup scope:** per section list, first occurrence wins. The same variable
  in both envvar sections is backed up in both, with each section's treatment.
- **Q2 — secret markers:** full `Not found` / `empty` markers; last-3 truncation
  applies only to real values.
- **Q3 — JSON pretty-print:** only `envvar` values parsing as JSON object/array.
- **Q4 — output shape:** separate `envvars_backed_up` / `envvars_failed` fields.
- **D5 — defaults:** envvar sections default subfolder `env` when `destsubfolder`
  is absent; origin must be exactly `"mistral workflows"`; run shape becomes
  timestamp → prune → files → envvars → skills; the envvar activity is best-effort
  per variable (R2 failures recorded as `<name>:r2_upload_failed:<detail>`).

## 4. Acceptance criteria

- `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker -q` passes,
  including new tests: full value backup, last-3 truncation, `Not found`/`empty`
  markers (full, also for secrets), JSON pretty-print (object/array vs raw),
  duplicate skipping (skill + envvar), absent envvar sections, per-variable R2
  failure recording, full workflow run with all four sections plus `cfudatabase`
  ignored, and no secret material in the result.
- Semgrep clean on `sync_testlog_to_r2.py` (same pre-existing `update_github_log.py`
  finding, untouched file).
- `README.md` documents the envvar sections, content rules, output fields and tests.

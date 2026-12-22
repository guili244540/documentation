# SPEC — `destsubfolder` support in `R2_ADDITIONAL` for sync-testlog-to-r2

- **Status:** proposed, 2026-12-22 (owner requested the change)
- **Branch:** `codeClean`
- **Scope:** `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`,
  `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`, `README.md`

## 1. Problem

The owner changed the deployment's `R2_ADDITIONAL` env var to a new shape:

- old: `"destfolder": "skill"` — the folder inside the run's `bk/<ts>/` prefix;
- new: `"destfolder": "bk"` + `"destsubfolder": "skill"` — `destfolder` now names
  the backup *root*, `destsubfolder` the folder inside each run's timestamped folder.

Today `_skills_backup_config` reads only `destfolder` and builds keys as
`bk/<ts>/<destfolder>/<name>.md`. With the new env var that yields
`bk/<ts>/bk/<name>.md` — the skill backup lands in the wrong place.

## 2. Requirements

- **R1 — `destsubfolder` support.** When `destsubfolder` is set, skill objects land at
  `bk/<ts>/<destsubfolder>/<name>.md` and
  `bk/<ts>/<destsubfolder>/<name>/assets/<path>`. With the owner's new env var
  (`destfolder: "bk"`, `destsubfolder: "skill"`) the keys are identical to what the
  old env var produced: `bk/<ts>/skill/<name>.md`.
- **R2 — `bk/` stays hardcoded.** The backup root `bk/` is not made configurable
  (owner decision, "leave it like this for now"); `destfolder` does not influence key
  construction when `destsubfolder` is present.
- **R3 — backward compatibility.** When `destsubfolder` is absent, the legacy
  `destfolder` value is used as the subfolder (old-format env vars keep working);
  when neither is set, the default stays `skills`.
- **R4 — everything else unchanged.** `destbucket` fallback to `R2_BUCKET_NAME`,
  config validation errors (`r2_additional_not_json`, `r2_backup_origin_unsupported`,
  `r2_backup_skill_list_invalid`), best-effort semantics, pruning, workbook upload,
  and the no-credentials rule are untouched.
- **R5 — tests and docs.** Tests cover the new format, the legacy fallback and the
  default; `README.md` is updated to match (env var example, key layout, test table).

## 3. Decisions

- **D1 — subfolder resolution order:** `destsubfolder` → legacy `destfolder` →
  default `"skills"` (stripped of `/` as today).
- **D2 — `destfolder` is reserved** for a future configurable backup root; ignored
  for key building while `bk/` remains hardcoded. Documented in the code docstrings
  and README so the new env var's `destfolder: "bk"` is not misleading.

## 4. Acceptance criteria

- `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker -q` passes,
  including:
  - the new-format `R2_ADDITIONAL` (`destfolder: "bk"`, `destsubfolder: "skill"`)
    produces keys `bk/<ts>/skill/<name>.md` (+ assets);
  - a legacy-format config (`destfolder` only) still produces
    `bk/<ts>/<destfolder>/<name>.md`;
  - no folder keys still defaults to `bk/<ts>/skills/<name>.md`.
- `nx run worker:semgrep` passes for `apps/worker/src/worker/workflows`.
- `README.md` documents the new `R2_ADDITIONAL` shape and the legacy fallback.

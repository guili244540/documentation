# IMPLEMENTATION_PLAN — Simplify the sync-testlog-to-r2 description in the README

## File-by-file changes

Only `README.md`, in the `sync-testlog-to-r2` bullet: replace the prose that
follows the `R2_ADDITIONAL` example JSON (from "Each section is optional" up to
"(FILES_API_KEY).") with a condensed single paragraph.

## Order of work

1. Rewrite the paragraph via a script that swaps the exact old text for the new
   text (single occurrence asserted).
2. Verify the diff touches only that paragraph.
3. Archive SPEC/IMPLEMENTATION_PLAN as `archive/SPEC.20261225c.md` and
   `archive/IMPLEMENTATION_PLAN.20261225c.md` (20261225 and 20261225b taken).

## Verification steps

- `git diff README.md` shows one contiguous replacement in the
  `sync-testlog-to-r2` bullet.
- New paragraph still contains the key tokens: `r2-backup-timestamp`,
  `r2-prune-backups`, `files_failed`, `envvarnodisplay`, `Not found`,
  `YYYYMMDDHHMISS`, `FILES_API_KEY`.

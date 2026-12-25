# SPEC — Simplify the sync-testlog-to-r2 description in the README

## Requirements

- The long prose after the `R2_ADDITIONAL` example in the `sync-testlog-to-r2`
  bullet of `README.md` is rewritten in a shorter form.
- All load-bearing facts are preserved: section optionality and per-section
  `destbucket`; `destfolder`/`destsubfolder` defaults; duplicate-entry dedup;
  unknown sections ignored; `<destfolder>/<ts>/` layout with the 14-digit UTC
  timestamp minted once per run; the run shape
  (`r2-backup-timestamp` → `r2-prune-backups` → files/envvars/skills backups);
  prune retention rules (1 year deleted, 1 week–1 year monthly, newer kept);
  envvar full vs envvarnodisplay last-3-chars with `Not found`/`empty` markers;
  best-effort per-item failures vs non-retryable config/401/403 errors; output
  fields; credentials never in output, `R2_*` read only in activities,
  skills fetched with `FILES_API_KEY`.

## Constraints

- Only `README.md` changes; the bullet stays a single paragraph (no new
  headings or lists) to match the surrounding style.
- No information is dropped, only compressed.

## Acceptance criteria

- The paragraph is substantially shorter than the original.
- `git diff README.md` touches only that paragraph.

## Decisions

- Keep the activity names and output field names verbatim (they are referenced
  by the tests table and are the stable API surface).

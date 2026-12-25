# IMPLEMENTATION_PLAN — Sync README with current env vars, R2_ADDITIONAL config, and schedules

## File-by-file changes

Only `README.md`:

1. In the `sync-testlog-to-r2` bullet, replace the inline `R2_ADDITIONAL`
   example JSON with the currently configured JSON.
2. After the environment-variable table, add a sentence noting the four
   credential variables (secrets) and that they are backed up truncated via
   `envvarnodisplay`.
3. Change "**Scheduled job**" to "**Scheduled jobs**": keep the
   `purge-testlog-files` table and add a second table for
   `sync-testlog-to-r2` (Mon–Fri at 13:00 and 21:00, status Scheduled).
4. In "How to deploy" step 4, mention creating both scheduled jobs.

## Order of work

1. Edit the `R2_ADDITIONAL` example JSON.
2. Add the secrets note after the env var table.
3. Add the second scheduled-job table.
4. Update deploy step 4.
5. Archive SPEC/IMPLEMENTATION_PLAN as `archive/SPEC.20261225b.md` and
   `archive/IMPLEMENTATION_PLAN.20261225b.md` (20261225 already taken).

## Verification steps

- `git diff README.md` shows only the four intended changes.
- New JSON in README matches the configured `R2_ADDITIONAL` value exactly.
- Both schedules present in the Scheduled jobs section.

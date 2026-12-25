# SPEC — Sync README with current env vars, R2_ADDITIONAL config, and schedules

## Requirements

1. The `R2_ADDITIONAL` example JSON in the `sync-testlog-to-r2` description is
   replaced with the currently configured value (envvar list now includes
   `GITHUB_LOG_REPO`, `R2_ENDPOINT_URL`, `R2_BUCKET_NAME`, `R2_ADDITIONAL`;
   envvarnodisplay lists `GITHUB_TOKEN`, `R2_ACCESS_KEY_ID`, `FILES_API_KEY`,
   `R2_SECRET_ACCESS_KEY`; skill list includes `sync-testlog-to-r2` and
   `directorate-a-advisory-agent-d3a`; an ignored `cfudatabase` section is
   present).
2. The environment-variable table notes which variables hold credentials
   (secrets): `GITHUB_TOKEN`, `FILES_API_KEY`, `R2_ACCESS_KEY_ID`,
   `R2_SECRET_ACCESS_KEY` — these are the ones backed up truncated (last 3
   chars) via `envvarnodisplay`.
3. A second scheduled job is documented: `sync-testlog-to-r2` on deployment
   `update-github-log-worker`, every Mon–Fri at 13:00 and 21:00.

## Constraints

- Only `README.md` changes. No values of secrets are recorded, only names.
- The env var → workspace secret mapping table is unchanged (all 8 variables
  already present).
- Keep the existing README style (inline JSON example, markdown tables).

## Acceptance criteria

- New `R2_ADDITIONAL` JSON matches the configured value.
- Scheduled jobs section lists both `purge-testlog-files` (every 10 min) and
  `sync-testlog-to-r2` (Mon–Fri 13:00 and 21:00).
- Deploy instructions mention both schedules.

## Decisions

- Keep the `R2_ADDITIONAL` example as compact inline JSON, matching the
  existing style of the bullet.
- Rename the section heading to "Scheduled jobs" (plural) with one table per
  job.

# SPEC — Extend `sync-testlog-to-r2` to back up Vibe skills to R2 via `R2_DATA_TO_BACKUP`

- **Status:** done, 2026-12-12
- **Branch:** `filesR2` (PR #5)
- **Scope:** `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`,
  `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`, `workflow/.env.example`,
  `README.md`, Vibe skill `sync-testlog-to-r2` (new version)

## 1. Problem

`sync-testlog-to-r2` currently copies only the workbook. The owner also wants selected
Mistral Vibe skills (context/Skills) backed up to R2, configurable through one env var so
that switching the destination bucket later is a single-variable update.

## 2. Requirements

- New deployment env var `R2_DATA_TO_BACKUP` holding JSON of the shape
  `{"skill": {"origin": "aiskill", "list": ["<skill-name>", ...], "destbucket": "docs", "destfolder": "skill"}}`.
  Top-level keys other than `skill` are ignored (room for future data types); a missing
  or empty var means no skill backup.
- `origin` must be `aiskill`; any other value fails non-retryable. `list` must be a list
  of non-empty strings; malformed JSON / structure fails non-retryable
  (`r2_data_to_backup_not_json`, `r2_backup_origin_unsupported:<origin>`,
  `r2_backup_skill_list_invalid`).
- Skill objects upload to `<destfolder>/<name>.md` (default folder `skills`) in
  `destbucket`, which falls back to `R2_BUCKET_NAME` when omitted. Fixed keys,
  overwritten each run ("last version"), same as the workbook.
- Backup content per skill is the SKILL.md form (frontmatter with name/description/version/
  sharing/aliases/notes + body verbatim — exactly what `read_skill` returns and
  `write_skill` accepts, so backups are directly restorable). Assets, when present, upload
  as `<destfolder>/<name>/assets/<path>`.
- Skills are fetched through the Mistral API (`client.beta.skills.list_async` /
  `get_async`, latest version) with a workspace API key: `SKILLS_API_KEY` if bound, else
  `FILES_API_KEY`, else the service-account client (same fallback pattern as
  `_files_client`). Credentials stay inside the activity; never logged or returned.
- Skill backup is best-effort and secondary to the workbook copy: a skill that is not
  found or fails to fetch/upload lands in `skills_failed` (name + error class only) and
  does not fail the run.
- `SyncTestLogToR2Output` gains `skills_backed_up: list[str]` and `skills_failed: list[str]`.
- Workflow name stays `sync-testlog-to-r2` (the chat skill references it); the skill
  backup is an optional add-on, empty by default.

## 3. Constraints

- Deterministic workflow code; all env reads, API and R2 I/O inside activities.
- No `GITHUB_API_RATE_LIMIT` on the new activity (it is not a GitHub call); retry policy
  3 attempts / backoff 2.0 like the other activities.
- README, `.env.example` and the Vibe skill updated per the AGENTS.md sync rule.

## 4. Acceptance criteria

- Full worker suite passes, including new tests: unset var → empty result and no R2 calls;
  valid config → `skills/<name>.md` in `destbucket`, result lists backed-up skills;
  invalid JSON / wrong origin / bad list → non-retryable errors; unknown or failing
  skill → recorded in `skills_failed`, run still succeeds; workflow-level test asserts
  the new output fields.
- Vibe skill `sync-testlog-to-r2` gets a new version documenting the skills backup.

## 5. Decisions

- One env var (`R2_DATA_TO_BACKUP`) carrying the whole backup spec, per the owner's
  decision; `destbucket` inside it is authoritative for skill objects so a new bucket
  later needs only a variable update.
- SKILL.md markdown (not a JSON envelope) as the per-skill format — directly restorable
  via `write_skill`.
- Latest version only; no version history (can be added via `list_versions` later).

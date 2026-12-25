# SPEC — Move the Mistral Files API operations into `qr_mistral_files.py`

## Context

After the storage/workbook separation, `update_github_log.py` still mixes
orchestration with a third external concern: the Mistral Files API
(`publish-testlog-file`, the `purge-testlog-files` retention cron, the
`_files_client` auth seam, the process-local `_published_registry`). This
spec moves that block into a new module `qr_mistral_files.py` (name chosen
by the owner), leaving `update_github_log.py` as pure orchestration plus
its input/output models. Publish and purge must move together: they share
the process-local registry, and the invariant "the purge only deletes what
this process published" depends on it.

## Requirements

1. New module `workflow/apps/worker/src/worker/workflows/qr_mistral_files.py`
   holds, verbatim: `SIGNED_URL_EXPIRY_HOURS`, `PURGE_MAX_AGE`,
   `PublishTestLogFileInput`, `PublishedFile`, `_published_registry`,
   `_now`, `_refresh_signed_url`, `_files_client`, the
   `publish-testlog-file` activity, `PurgeOldTestLogFilesInput`, the
   `purge-old-testlog-files` activity, `PurgeTestLogFilesInput` and the
   `PurgeTestLogFiles` workflow.
2. `XLSX_MEDIA_TYPE` is shared with `r2_common.py` (R2 backup content
   types), so it moves to `testlog_workbook.py` — the module that owns the
   workbook file format — and both `qr_mistral_files.py` and `r2_common.py`
   import it from there. Moving it into `qr_mistral_files.py` would create
   a circular import (`update_github_log` ↔ `qr_mistral_files`).
3. `update_github_log.py` keeps only: `GITHUB_API_RATE_LIMIT`, the
   entry/commit/verify models, the three activities, the `UpdateGitHubLog`
   workflow, and an import of `PublishTestLogFileInput` /
   `publish_testlog_file` from `qr_mistral_files`. No re-export shims for
   the moved names.
4. Activity and workflow names, timeouts, retry policies, rate limits,
   env vars (`FILES_API_KEY`) and all behavior are unchanged. Worker
   registration is unaffected: `entrypoints/worker.py` discovers workflow
   classes package-wide in `worker.workflows`.
5. Tests are repointed, not rewritten: imports and monkeypatch targets
   move from `update_github_log` to `qr_mistral_files` (and
   `XLSX_MEDIA_TYPE` to `testlog_workbook`); fakes, fixtures and
   assertions stay identical. `FakeFilesAPI` / `install_fake_files` stay
   in `test_update_github_log.py` (shared fixture module) but patch
   `qr_mistral_files`.

## Constraints

- No behavior change: same signed-URL TTL, same purge age, same
  best-effort failure semantics (empty `PublishedFile` on upload failure),
  same registry invariant.
- Local session per AGENTS.md: file edits only, no git state changes.
- `README.md` line ~147 (`PURGE_MAX_AGE` in `update_github_log.py`) must
  be updated to the new module; check for other module-location mentions.

## Acceptance criteria

- `bash tools/uv.sh run --all-packages pytest apps/worker` → 82 passed.
- semgrep on `apps/worker/src/worker/workflows` → no new findings
  (baseline: 1 pre-existing `top-level-httpx-import`).
- `update_github_log.py` contains no Files API names except the import
  line; `qr_mistral_files.py` imports nothing from `update_github_log`,
  `github_log_client` or `r2_common`.
- `r2_common.py` and `test_sync_testlog_to_r2.py` import `XLSX_MEDIA_TYPE`
  from `testlog_workbook`.

## Decisions

- Module name `qr_mistral_files.py`, chosen by the owner.
- `XLSX_MEDIA_TYPE` → `testlog_workbook.py`: it is a property of the
  workbook file format, consumed by two backends (Mistral Files API,
  Cloudflare R2); the format-owning module is the only cycle-free home.
- No re-export shims: every consumer (src and tests) imports moved names
  from their new module directly, keeping the separation honest.
- Test file names unchanged (`test_publish_testlog_file.py`,
  `test_purge_testlog_files.py` describe behavior, not module layout).

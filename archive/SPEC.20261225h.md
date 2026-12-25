# SPEC — Separate repo (storage) operations from workbook (Excel) operations in the test-log worker

## Context

`update_github_log.py` interleaves two concerns inside every activity:
storage I/O (GitHub Contents API GET/PUT) and workbook manipulation
(openpyxl load/parse/edit/save). The helper-level split already exists
(`github_log_client.py` for GitHub plumbing, `testlog_workbook.py` for
sheet helpers), but the activities themselves mix both, so the workbook
logic is not reusable and swapping the storage backend (e.g. R2, a local
file) would mean rewriting the activities. Goal: draw a clean seam so the
storage backend can change in the future without touching workbook logic,
and vice versa.

## Requirements

1. A storage port with compare-and-swap semantics, expressed over opaque
   bytes plus an opaque version string:
   - `read() -> (content, version)` — fetch the current workbook.
   - `write(content, version, message) -> WriteResult` — replace the
     workbook only if `version` still matches (CAS); a mismatch raises the
     same conflict error GitHub's 409 maps to today
     (`github_write_conflict_file_changed_since_read`).
   - Exactly one implementation today: GitHub Contents API, in
     `github_log_client.py`. No plugin registry, no factory machinery
     beyond a single module-level selection seam.
2. Workbook logic as pure functions on bytes in `testlog_workbook.py`,
   with no I/O, no environment reads and no GitHub imports:
   - inspect: `(headers, existing_test_ids, next_test_id)` from content.
   - apply entry: append or in-place update, returning the new content
     (style copying, Lists validation, data-validation rebuild included).
   - find entry: locate a row by Test ID and compare its question,
     returning the same detail strings verify uses today.
   - All functions raise the same `WorkflowError` codes as today
     (`github_log_file_not_a_workbook`, `unexpected_sheet_structure`,
     `test_id_not_found:<id>`, `test_id_already_exists:<id>`,
     `invalid_<field>:...`).
3. The activities in `update_github_log.py` (`github-read-testlog`,
   `github-commit-testlog`, `github-verify-testlog`) become thin
   orchestration: storage read → workbook transform → storage write.
   Their names, timeouts, retry policies and rate limits are unchanged;
   in particular `github-commit-testlog` keeps
   `retry_policy_max_attempts=1` (the CAS version makes a replay fail
   honestly).
4. Verify keeps its current semantics and stays in the activity layer
   (it combines a storage re-read, a version comparison and a workbook
   lookup): re-GET, compare version, then find the row by Test ID and
   question.
5. Public surface unchanged: `UpdateGitHubLog`, `PurgeTestLogFiles`,
   `read_testlog`, `ReadTestLogInput`, `SheetState`, `NewTestEntry`,
   `GITHUB_API_RATE_LIMIT`, `_github_config` remain importable from
   `worker.workflows.update_github_log` (consumed by
   `download_testlog.py` and `sync_testlog_to_r2.py`). All pydantic
   input/output models keep their exact fields.

## Constraints

- No behavior change: same workflow and activity names, same env vars
  (`GITHUB_LOG_*`), same error codes and messages, same dry-run and
  `update_existing` semantics, same publish/purge behavior.
- The Mistral Files API publish/purge code (`publish-testlog-file`,
  `purge-old-testlog-files`, `_published_registry`, `_files_client`) is
  out of scope and untouched.
- Renaming the workflow, deployment or env vars (`update-github-log`,
  `GITHUB_LOG_*`) is explicitly out of scope — it is a deployment-level
  change (schedules API) and must be a separate effort.
- `UpdateGitHubLogOutput` keeps its GitHub-shaped fields
  (`commit_sha`, `commit_url`, `file_url`); generalising them is out of
  scope.
- Test seams keep working: tests monkeypatch `_github_async_client`,
  `_files_client` and `_published_registry`. If a seam moves to the
  module that owns it, the tests' monkeypatch targets are updated
  accordingly — assertions and fakes stay the same.
- Local session per AGENTS.md: file edits only, no git state changes.
- `README.md` is updated afterwards if it describes the module layout,
  so it stays in sync with the code.

## Acceptance criteria

- The full existing test suite passes:
  `test_update_github_log.py`, `test_download_testlog.py`,
  `test_publish_testlog_file.py`, `test_purge_testlog_files.py`,
  `test_sync_testlog_to_r2.py` (monkeypatch targets may be repointed to
  the owning module; no assertion changes).
- `testlog_workbook.py` contains no `httpx`, GitHub or `os.environ`
  references; the storage code contains no `openpyxl` imports.
- No activity in `update_github_log.py` iterates worksheet rows inline;
  all row logic lives in `testlog_workbook.py`.
- Swapping the storage backend requires implementing only the storage
  port; workbook functions and activity orchestration are untouched.
- Error codes and user-visible messages are byte-identical to today for
  every failure path covered by the existing tests.

## Decisions

- The port is a small `Protocol` (read/write over bytes + version)
  with one GitHub implementation; selection goes through a module-level
  seam function that tests can monkeypatch, mirroring the existing
  `_files_client` pattern. No abstract base class hierarchy, no
  registry.
- The version string is opaque to the workflow layer; only the storage
  implementation interprets it (GitHub blob sha today). The workflow
  never compares versions itself except through the port's verify
  helper.
- Workbook functions take and return base64-encoded content (matching
  the existing activity payloads) rather than raw bytes, to avoid
  re-encoding at every activity boundary.
- `NewTestEntry` stays defined in `update_github_log.py`; the workbook
  module keeps its `TYPE_CHECKING` import to avoid a circular import.
- Verify is not moved into the workbook module: it is orchestration
  (storage + version + workbook), so it stays in the activity layer
  where the storage port is visible.
- Recorded deviation (implementation): `verify_testlog` now surfaces the
  same codes as `read_testlog` for malformed re-GET responses
  (`github_log_file_too_large_or_unexpected_response`) and unloadable
  workbooks (`github_log_file_not_a_workbook`), where it previously mapped
  both to `github_unexpected_response`; a re-GET body missing the `sha`
  key now raises instead of reporting "blob sha changed after commit".
  These paths are not covered by tests and are unreachable in practice
  (verify re-reads a workbook just written successfully);
  `github_unexpected_response` remains in use for malformed write
  responses. All tested error messages are byte-identical.

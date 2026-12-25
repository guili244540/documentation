# IMPLEMENTATION_PLAN — Separate repo (storage) operations from workbook (Excel) operations

Implements `SPEC.md` (storage port + pure workbook functions + thin activities).
Base: `codeClean` branch, working tree as-is. Local session: file edits only,
no git state changes until the archiving step.

## File-by-file changes

### 1. `workflow/apps/worker/src/worker/workflows/github_log_client.py`

Add the storage port and its single GitHub implementation; existing helpers
(`_github_config`, `_github_async_client`, `_require_ok`, `_contents_url`,
`_auth_headers`, `_retry_after`) are unchanged.

- New `StoreWriteResult` model: `commit_sha`, `commit_url`, `file_url`,
  `new_version` (the opaque version string; GitHub blob sha today).
- New `TestLogStore` Protocol:
  - `async read() -> tuple[str, str]` — `(content_b64, version)`.
  - `async write(content_b64: str, version: str, message: str) -> StoreWriteResult`
    — compare-and-swap on `version`; a mismatch raises
    `github_write_conflict_file_changed_since_read` (non-retryable), exactly
    like the 409 mapping today.
- New `GitHubTestLogStore(cfg)` implementing the Protocol. It absorbs the
  code moved out of `update_github_log.py`:
  - the GET + response parsing currently in `_get_contents` /
    `read_testlog` / `verify_testlog` (base64 + encoding checks,
    `github_api_unavailable`, `github_log_file_too_large_or_unexpected_response`);
  - the PUT block currently in `commit_testlog` (message/content/sha/branch
    payload, `_require_ok(response, 200, 201)`, `github_unexpected_response`).
  - It resolves `_github_async_client` in *this* module's namespace — this is
    what makes the test repoint in step 4 necessary.
- New module-level seam `_testlog_store() -> TestLogStore` returning
  `GitHubTestLogStore(_github_config())`; tests may monkeypatch it,
  mirroring the `_files_client` pattern.

### 2. `workflow/apps/worker/src/worker/workflows/testlog_workbook.py`

Add pure workbook functions (base64 in/out per the SPEC decision); existing
helpers (`EXPECTED_HEADERS`, `_require_headers`, `_lists_values`,
`_normalise_entry`, `_rebuild_data_validations`, `_last_data_row`) are
unchanged. No `httpx`, no `os.environ`, no GitHub imports.

- New `LogInspection` model: `headers: list[str]`,
  `existing_test_ids: list[int]`, `next_test_id: int`.
- New `EntryMatch` model: `verified: bool`, `detail: str`.
- New `_inspect_log(content_b64, sheet, header_row) -> LogInspection` —
  absorbs the workbook load, `_require_headers` and Test ID scan from
  `read_testlog`. Same error codes
  (`github_log_file_not_a_workbook`, `unexpected_sheet_structure`).
- New `_apply_entry(content_b64, entry, test_id, update_existing, sheet,
  lists_sheet, header_row, last_row) -> str` — absorbs `_locate_row` (moved
  here from `update_github_log.py`), the value-writing loop with style
  copying, `_rebuild_data_validations` and the save + base64 encode from
  `commit_testlog`. Same error codes (`test_id_not_found:<id>`,
  `test_id_already_exists:<id>`, `invalid_<field>:...`).
- New `_find_entry(content_b64, test_id, question, sheet, header_row)
  -> EntryMatch` — absorbs the row scan from `verify_testlog`, keeping the
  three detail strings verbatim ("row found with matching question",
  "row found but question differs", "row not found in file after commit").
- `NewTestEntry` stays imported under `TYPE_CHECKING` from
  `update_github_log` (no circular import at runtime).

### 3. `workflow/apps/worker/src/worker/workflows/update_github_log.py`

Rewire the three activities to delegate; delete the moved code.

- `read_testlog`: `cfg = _github_config()`; `store = _testlog_store()`;
  `(content_b64, blob_sha) = await store.read()`;
  `inspection = _inspect_log(content_b64, cfg["sheet"], cfg["header_row"])`;
  publish call unchanged; `SheetState` returned with the same fields
  (`blob_sha` keeps its name).
- `commit_testlog`: `new_b64 = _apply_entry(...)` with the cfg sheet
  parameters; `result = await store.write(new_b64, params.blob_sha,
  params.commit_message)`; map to `CommitResult` (`new_blob_sha =
  result.new_version`). Decorator untouched
  (`retry_policy_max_attempts=1`, rate limit, timeouts).
- `verify_testlog`: `(content_b64, version) = await store.read()`; version
  mismatch returns `VerifyResult(verified=False, detail="blob sha changed
  after commit")`; `match = _find_entry(...)`; publish call unchanged;
  `VerifyResult` fields unchanged.
- Delete `_get_contents` and `_locate_row` (moved to steps 1 and 2).
- Keep `from worker.workflows.github_log_client import _github_async_client,
  _auth_headers, _github_config` and the `EXPECTED_HEADERS` import as
  re-exports with a comment: `sync_testlog_to_r2.py` calls
  `update_github_log._github_async_client(cfg)` /
  `._auth_headers(cfg)` / `._github_config()` directly, and the tests import
  `EXPECTED_HEADERS` from this module. Drop `_contents_url` / `_require_ok`
  imports if unused.
- Publish/purge activities, `_published_registry`, `_files_client`, the
  workflow classes and all pydantic models: untouched.

### 4. `workflow/apps/worker/tests/test_update_github_log.py`

- `install_fake_github`: repoint
  `monkeypatch.setattr(update_github_log, "_github_async_client", ...)` to
  `monkeypatch.setattr(github_log_client, "_github_async_client", ...)`
  (import `worker.workflows.github_log_client` as a module). The store now
  resolves the client factory in `github_log_client`'s namespace, so the old
  target would no longer intercept anything.
- No changes to `FakeGitHub`, fixtures or assertions.
- `test_download_testlog.py` imports `install_fake_github` from this module,
  so it follows automatically — verify, don't edit preemptively.

### 5. `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`

No change expected: it patches `update_github_log._github_async_client`,
which stays valid because `sync_testlog_to_r2._fetch_github_file` calls it
through the `update_github_log` namespace (kept as a re-export in step 3).
Confirm by running the suite; only edit if a test actually fails.

### 6. `README.md`

Check for module-layout descriptions. The only known mention
(`PURGE_MAX_AGE` in `update_github_log.py`, line ~147) stays valid because
the purge code does not move. Update only if something describes the old
layout; also confirm `workflow/apps/worker/tests/README.md`'s test count
(82) is still accurate.

## Order of work

1. Step 1 (`github_log_client.py`): add the port, `GitHubTestLogStore` and
   the `_testlog_store()` seam. Nothing imports them yet; the module must
   still import cleanly.
2. Step 2 (`testlog_workbook.py`): add the three pure functions and the two
   result models.
3. Step 3 (`update_github_log.py`): rewire the three activities, delete
   `_get_contents` / `_locate_row`, keep the re-export imports.
4. Step 4 (test repoint): update `install_fake_github`, then run the full
   suite. Fix fallout before touching anything else.
5. Step 5/6: confirm `test_sync_testlog_to_r2.py` and `README.md` need no
   edits.
6. Archive `SPEC.md` and `IMPLEMENTATION_PLAN.md` into `archive/` with the
   completion date as midfix (`SPEC.<yyyymmdd>.md`,
   `IMPLEMENTATION_PLAN.<yyyymmdd>.md`); check for same-day suffix
   collisions (`b`, `c`, …) like the existing archives use.

## Verification steps

- `cd workflow/apps/worker && python -m pytest -q` → `82 passed`, same
  count as `tests/README.md` records (no tests added or removed).
- `grep -n "openpyxl" workflow/apps/worker/src/worker/workflows/github_log_client.py`
  → no matches; `grep -nE "httpx|os\.environ" .../testlog_workbook.py` → no
  matches.
- `grep -n "iter_rows" .../update_github_log.py` → no matches inside the
  activities (row logic fully delegated).
- Every `WorkflowError` code accepted today still appears in the codebase:
  `github_api_unavailable`, `github_log_file_too_large_or_unexpected_response`,
  `github_log_file_not_a_workbook`, `github_unexpected_response`,
  `github_write_conflict_file_changed_since_read`,
  `unexpected_sheet_structure`, `test_id_not_found:`, `test_id_already_exists:`,
  `invalid_`.
- `git diff --stat` touches only the files listed above (plus the archived
  SPEC/PLAN at the end).
- Spot-check one workflow test end-to-end (e.g.
  `test_appends_next_test_id_and_verifies`) to confirm the fake GitHub
  still intercepts both the GET and the PUT through the repointed seam.

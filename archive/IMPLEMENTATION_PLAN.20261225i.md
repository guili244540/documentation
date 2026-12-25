# IMPLEMENTATION_PLAN — Move the Mistral Files API operations into `qr_mistral_files.py`

Implements `SPEC.md`. Base: current dirty working tree (storage/workbook
refactor already done and verified). Local session: file edits only.

## File-by-file changes

### 1. NEW `workflow/apps/worker/src/worker/workflows/qr_mistral_files.py`

Create with the moved block, verbatim from `update_github_log.py`:
module docstring (Files API publishing + retention purge, registry
invariant), imports (`os`, `time`, `timedelta`, `workflows`, pydantic,
`XLSX_MEDIA_TYPE` from `testlog_workbook`), then `SIGNED_URL_EXPIRY_HOURS`,
`PURGE_MAX_AGE`, `PublishTestLogFileInput`, `PublishedFile`,
`_published_registry`, `_now`, `_refresh_signed_url`, `_files_client`,
`publish_testlog_file`, `PurgeOldTestLogFilesInput`,
`purge_old_testlog_files`, `PurgeTestLogFilesInput`, `PurgeTestLogFiles`.
Lazy imports (`base64`, `structlog`, `utils.mistral`) stay inside the
functions, as today. Adjust only cross-references in docstrings that name
`update_github_log.py` as the home.

### 2. `workflow/apps/worker/src/worker/workflows/testlog_workbook.py`

Add the `XLSX_MEDIA_TYPE` constant (moved from `update_github_log.py`)
with its "media type of the log workbook" comment, near `EXPECTED_HEADERS`.

### 3. `workflow/apps/worker/src/worker/workflows/update_github_log.py`

- Delete: `XLSX_MEDIA_TYPE`, `SIGNED_URL_EXPIRY_HOURS`, `PURGE_MAX_AGE`
  constants; `PublishTestLogFileInput`, `PublishedFile`,
  `_published_registry`, `_now`, `_refresh_signed_url`, `_files_client`,
  `publish_testlog_file`, `PurgeOldTestLogFilesInput`,
  `purge_old_testlog_files`, `PurgeTestLogFilesInput`, `PurgeTestLogFiles`.
- Delete `import time` (only `_now` used it); keep `import os`
  (`os.path.basename` in read/verify).
- Add `from worker.workflows.qr_mistral_files import (
  PublishTestLogFileInput, publish_testlog_file)`.
- Update the module docstring: Files API publishing/retention now lives in
  `qr_mistral_files.py`.

### 4. `workflow/apps/worker/src/worker/workflows/r2_common.py`

Line 10: import `XLSX_MEDIA_TYPE` from `worker.workflows.testlog_workbook`
instead of `worker.workflows.update_github_log`.

### 5. `workflow/apps/worker/tests/test_update_github_log.py`

- Import line: add `qr_mistral_files` to
  `from worker.workflows import github_log_client, update_github_log`.
- `install_fake_files` (lines ~187-189): repoint both `monkeypatch.setattr`
  targets from `update_github_log` to `qr_mistral_files`.
- Line ~468: `update_github_log._published_registry` →
  `qr_mistral_files._published_registry`.

### 6. `workflow/apps/worker/tests/test_publish_testlog_file.py`

- `from worker.workflows import update_github_log` → `... import qr_mistral_files`.
- `from worker.workflows.update_github_log import (` →
  `from worker.workflows.qr_mistral_files import (`.
- Replace all `update_github_log._` prefixes with `qr_mistral_files._`
  (registry assertions, `_files_client()` calls). Do NOT touch
  `from test_update_github_log import ...` (shared fixtures stay there).

### 7. `workflow/apps/worker/tests/test_purge_testlog_files.py`

Same three edits as file 6 (module import, name import, `update_github_log._`
→ `qr_mistral_files._` for `_now` and `_published_registry`).

### 8. `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`

Line 38: `from worker.workflows.update_github_log import XLSX_MEDIA_TYPE`
→ `from worker.workflows.testlog_workbook import XLSX_MEDIA_TYPE`.
Line 195 (`update_github_log._github_async_client` patch) stays — that
re-export is unchanged.

### 9. `workflow/apps/worker/tests/test_download_testlog.py`

No change expected: it imports `read_testlog` (stays) and the shared
`install_fake_files` (repointed in file 5). Verify by running.

### 10. `README.md`

Line ~147: `` `PURGE_MAX_AGE` in `update_github_log.py` `` →
`` `PURGE_MAX_AGE` in `qr_mistral_files.py` ``. Grep for any other
module-location mentions of the moved code.

## Order of work

1. File 2 (constant home), then file 1 (new module) — imports resolve.
2. File 3 (strip + import), file 4 (r2_common import).
3. Files 5-8 (test repoints).
4. Run the full suite; fix fallout before anything else.
5. File 10 (README), then semgrep.
6. Archive SPEC/PLAN with the completion-date midfix (20261225; suffixes
   b-h taken, next free letter).

## Verification steps

- `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker`
  → 82 passed.
- semgrep (nx is not installed locally; run the target's command directly,
  with `LD_PRELOAD=/usr/lib/x86_64-linux-gnu/libstdc++.so.6` to work around
  the environment's stale libstdc++) → still exactly 1 pre-existing
  finding, none new.
- `grep -n "publish_testlog_file\|_files_client\|_published_registry\|PURGE_MAX_AGE\|PurgeTestLogFiles" apps/worker/src/worker/workflows/update_github_log.py`
  → only the import line.
- `grep -n "from worker.workflows" apps/worker/src/worker/workflows/qr_mistral_files.py`
  → only `testlog_workbook`.
- `git diff --stat` touches only the files listed above.

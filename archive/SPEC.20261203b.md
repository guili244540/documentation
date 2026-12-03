# SPEC — Make the worker workflow-level tests runnable in any environment

- **Status:** in progress, 2026-12-03
- **Branch:** `filesCheck`
- **Scope:** `workflow/apps/worker/tests/` plus one small production change in
  `update_github_log.py` (see §3).

## 1. Problem

13 workflow-level tests (`test_download_testlog.py`, `test_update_github_log.py`) failed with
`temporalio.exceptions.TimeoutError: Workflow timed out (START_TO_CLOSE)` in every sandbox,
identically on the base commit. Root-caused in a scratch copy:

1. **Rate-limit queue never polled (9 tests).** The SDK routes any activity with `rate_limit=`
   onto a suffixed task queue (`<queue>-rate-limited-<uuid>`, see
   `mistralai/workflows/core/rate_limiting/rate_limit.py` and the scheduling branch in
   `core/activity.py`). `create_test_worker` only polls the base queue, so `read_testlog`
   (rate-limited) never starts and the workflow hits its 10 s execution timeout. The
   time-skipping harness itself works fine (verified with a trivial workflow).
2. **Assertion style (4 tests).** Once running, the app raises the correct
   `WorkflowError("unexpected_sheet_structure:...")` etc., but `handle.result()` raises
   temporalio's `WorkflowFailureError`, whose `str()` is just "Workflow execution failed"; the
   detail is in `__cause__`. `pytest.raises(Exception, match=...)` only sees the top message.

## 2. Decision

Fix the test harness only:

- An autouse fixture in `conftest.py` patches `mistralai.workflows.core.activity.get_rate_limit`
  to return `None`, so activities schedule on the base queue. Rate limiting is platform
  behavior (enforced by the production worker's extra polls, `core/worker_polls.py`), not what
  these tests exercise. Decoration-time use of `get_rate_limit` has already run at import.
- A small `error_text()` helper in `test_update_github_log.py` walks the exception cause chain
  (collecting `str()` and `.message`), and the five `pytest.raises(..., match=...)` sites assert
  the pattern against it.

## 3. Production change (required for the last 2 tests)

The workflow body raised plain `ValueError` for input-validation errors ("Test ID … already
exists", "not found in the log", "requires an explicit test_id", "Commit verification failed").
In the resolved temporalio version, a workflow-body exception makes the *workflow task*
retry until the execution timeout, so those error paths could never surface as a clean failure.
Verified in a scratch copy: switching them to `workflows.WorkflowError(..., non_retryable=True)`
fails the workflow immediately with the same message. This also matches the file's own activity
error style (`WorkflowError(non_retryable=True)`) and avoids pointless retries of permanent
input errors. Messages are unchanged, so chat/skill matchers are unaffected.

## 3. Acceptance criteria

- `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker -q` → 28 passed, 0 failed,
  in this sandbox.
- `git diff` touches `apps/worker/tests/` and the four `raise ValueError(...)` →
  `raise workflows.WorkflowError(..., non_retryable=True)` sites in the `update-github-log`
  workflow body; messages unchanged.
- README needs no change (test command and user-visible messages unchanged).

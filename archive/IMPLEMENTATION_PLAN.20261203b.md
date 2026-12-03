# IMPLEMENTATION PLAN — Make the worker workflow-level tests runnable anywhere

1. `workflow/apps/worker/tests/conftest.py`
   - Add an autouse fixture patching `mistralai.workflows.core.activity.get_rate_limit` to
     `lambda func: None` so rate-limited activities schedule on the base task queue.
2. `workflow/apps/worker/tests/test_update_github_log.py`
   - Add `error_text(error)` helper walking the `__cause__` chain (str + .message).
   - Convert the five `pytest.raises(Exception, match=...)` sites (lines ~297, 325, 346, 407, 413)
     to `pytest.raises(Exception) as exc_info` + `assert pattern in error_text(exc_info.value)`.
3. `workflow/apps/worker/src/worker/workflows/update_github_log.py` — in the `update-github-log`
   workflow body, change the four `raise ValueError(...)` sites to
   `raise workflows.WorkflowError(..., non_retryable=True)` (same messages), so workflow-body
   validation errors fail cleanly instead of retrying the workflow task until the execution
   timeout. Verified in a scratch copy first.
4. Verify: `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker -q` → 28 passed.
4. Wrap-up: move SPEC.md/IMPLEMENTATION_PLAN.md to `archive/SPEC.20261203b.md` /
   `archive/IMPLEMENTATION_PLAN.20261203b.md` (the plain 20261203 names are taken by the previous
   task). Leave the working tree dirty (local session; owner commits).

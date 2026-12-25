# SPEC — Move env-var and skill helpers out of sync_testlog_to_r2.py

## Requirements

1. `_pretty_json` and `_envvar_content` move from
   `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py` to
   `r2_common.py` (env-var plumbing lives with the other backup plumbing).
2. `_skills_client`, `_fetch_skill`, `_skill_to_markdown` and `_skill_assets` move
   to a new `workflow/apps/worker/src/worker/workflows/r2_skills.py`; only the
   `r2_backup_skills` activity stays in the main module.
3. The main module imports `_skills_client` by name
   (`from worker.workflows.r2_skills import _skills_client`) so the tests'
   `monkeypatch.setattr(sync_testlog_to_r2, "_skills_client", ...)` seam keeps working
   unchanged (the activity resolves it as a module global at call time).

## Constraints

- No behavior change: same function bodies, same activity names, same error codes.
- No test changes required; the 82 tests must still pass:
  `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker`.
- Main module should end up around ~340 lines.

## Acceptance criteria

- `sync_testlog_to_r2.py` no longer defines the six moved functions.
- `r2_common.py` defines `_pretty_json`/`_envvar_content`; `r2_skills.py` defines the
  four skill helpers.
- Full worker test suite passes (82 passed).

## Decisions

- `import os` is dropped from the main module (no longer used there); `r2_skills.py`
  imports `os` itself for `_skills_client`.

# SPEC — Shorten sync_testlog_to_r2.py (docstring, shared helpers, prune split)

## Requirements

Refactor `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py` to be
shorter without changing behavior:

1. Module docstring reduced to a short summary plus a pointer to the README's
   `sync-testlog-to-r2` section for the full configuration/layout documentation.
2. A shared `_r2_context()` helper replacing the repeated
   `cfg = _r2_config()` / `config = _backup_config()` / `client = _r2_client(cfg)` /
   logger boilerplate in the four activities.
3. A shared `_upload_object(...)` helper replacing the repeated
   `put_object` + `try/except` + `_r2_error_detail` + failure-recording pattern in
   the files/envvars/skills activities.
4. The prune logic (`r2_prune_backups`, `_folders_to_delete`, `_parse_ts`, related
   models/constants) moved to a sibling module `r2_prune.py` in the same package,
   re-exported/imported by `sync_testlog_to_r2.py` so the workflow definition and
   external references keep working.

## Constraints

- No behavior change: same activity names, same output models/fields, same error
  codes, same monkeypatch seams the tests rely on (test patch targets may be
  updated to the new module where code moved).
- The 82 tests must still pass:
  `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker`.
- Minimal diff outside the refactor; match existing style.

## Acceptance criteria

- File length reduced (target: docstring + helpers + split land around 500-650
  lines in the main module).
- Full worker test suite passes (82 passed).
- `git status` shows only the intended source/test files plus archived spec files.

## Decisions

- Keep all public activity objects importable from
  `worker.workflows.sync_testlog_to_r2` (the worker wiring and tests import from
  there); the prune module is imported by it.
- `_r2_context()` returns `(cfg, config, r2, logger)`; activities that don't need
  all four still use it for uniformity.

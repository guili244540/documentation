# IMPLEMENTATION_PLAN — Dedup + tidy update_github_log.py (items 1-4)

## File-by-file changes

Only `workflow/apps/worker/src/worker/workflows/update_github_log.py`:

1. Add `_get_contents(cfg)` helper (GET + RequestError mapping + `_require_ok(200)`);
   use it in `read_testlog` and `verify_testlog`.
2. Replace the module docstring with a short summary + README pointer.
3. Add `_locate_row(ws, mapping, header_row, test_id, update_existing)` helper;
   use it in `commit_testlog`.
4. Wrap over-long lines in `verify_testlog`, `read_testlog`,
   `purge_old_testlog_files`.

## Order of work

1. Read the actual file (the user's paste is a stale snapshot).
2. Apply edits 1-4 via exact-match replacements.
3. Run `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker`.
4. Archive SPEC/IMPLEMENTATION_PLAN as `archive/SPEC.20261225g.md` and
   `archive/IMPLEMENTATION_PLAN.20261225g.md`.

## Verification steps

- 82 tests pass.
- `git diff` on the module shows only the four intended changes.

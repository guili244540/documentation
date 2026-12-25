# SPEC — Dedup + tidy update_github_log.py (items 1-4, skip the files-cluster move)

## Requirements

Behavior-neutral cleanups in
`workflow/apps/worker/src/worker/workflows/update_github_log.py`:

1. Extract the identical GET-workbook request block shared by `read_testlog` and
   `verify_testlog` into a `_get_contents(cfg)` helper. The response-parsing and
   workbook-loading blocks stay per-activity where their error codes differ
   (`github_log_file_too_large_or_unexpected_response` /
   `github_log_file_not_a_workbook` in read vs `github_unexpected_response` in
   verify) — merging those would change behavior.
2. Shrink the module docstring to a short summary + pointer to the README
   (which documents `update-github-log` in detail).
3. Extract `commit_testlog`'s row-location block (find-by-id vs append-row) into
   a `_locate_row(...)` helper returning `(row_index, source_row)`.
4. Wrap the over-long lines (the `VerifyResult(...)` returns in `verify_testlog`,
   the `github_log_file_too_large_or_unexpected_response` raise, the `stale`
   comprehension in `purge_old_testlog_files`) — formatting only.

## Constraints

- No behavior change: same error codes, same exception tuples, same outputs.
- No test changes; 82 tests must pass:
  `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker`.
- The Files-API publish/purge cluster stays in the main module (item 5 skipped).

## Acceptance criteria

- `_get_contents` and `_locate_row` exist and are used by the activities.
- Docstring reduced; long lines wrapped.
- 82 tests pass.

## Decisions

- `_get_contents` covers only the byte-identical GET + `_require_ok(response, 200)`
  block; the divergent parse/load blocks remain inline to preserve exact error
  codes and exception tuples.

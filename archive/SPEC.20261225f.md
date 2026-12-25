# SPEC — Split GitHub-client and workbook helpers out of update_github_log.py

## Requirements

Move two helper clusters verbatim out of
`workflow/apps/worker/src/worker/workflows/update_github_log.py`:

1. GitHub HTTP client cluster → new `github_log_client.py`:
   `_github_config`, `_github_async_client`, `_retry_after`, `_require_ok`,
   `_contents_url`, `_auth_headers`.
2. Workbook/sheet cluster → new `testlog_workbook.py`:
   `EXPECTED_HEADERS`, `LISTS_HEADER_ALIASES`, `_norm_header`,
   `_header_column_map`, `_require_headers`, `_lists_values`, `_normalise_entry`,
   `_rebuild_data_validations`, `_last_data_row`.

The main module imports all moved names back (`from ... import ...`), so every
existing reference keeps working unchanged:

- tests patch `update_github_log._github_async_client` — works because the name
  stays bound in the main module and activities resolve it as a module global;
  `sync_testlog_to_r2` accesses it as `update_github_log._github_async_client`,
  also unchanged;
- `test_update_github_log.py` imports `EXPECTED_HEADERS` from `update_github_log` —
  re-exported;
- `GITHUB_API_RATE_LIMIT` and `XLSX_MEDIA_TYPE` stay in the main module (the sync
  module imports them from there).

`testlog_workbook._normalise_entry` is annotated with `NewTestEntry`; use a
`TYPE_CHECKING` import to avoid a runtime circular import.

## Constraints

- Function bodies move verbatim; no behavior change.
- Files/publish/purge cluster, models, activities and the workflow stay in the
  main module. Module docstring unchanged (out of scope).
- 82 tests must pass:
  `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker`.

## Acceptance criteria

- Main module drops by roughly 250 lines; no test file changes.
- Full worker test suite passes (82 passed).

## Decisions

- Re-export moved names from the main module rather than updating importers —
  keeps the diff minimal and the public surface stable.

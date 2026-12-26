# SPEC — Rename `testlog` identifiers to `qa_records` (code only)

## Requirements

Avoid the token `testlog` in code identifiers because it can be confused with the
project's validation tests. Rename all tier-1 (internal code) occurrences to the
`qa_records` theme (questions & answers records), consistent with the earlier
`TestLogStore` → `QaRecordsStore` rename.

## Scope decisions (confirmed by owner)

- **Tier 1 — rename:** Python identifiers (classes, functions, modules), file names,
  docstrings/prose, tests, and README references to those identifiers.
- **Tier 2 — keep:** workflow name strings (`download-testlog`, `purge-testlog-files`,
  `sync-testlog-to-r2`), activity name strings (`github-read-testlog`,
  `github-commit-testlog`, `github-verify-testlog`, `publish-testlog-file`,
  `purge-old-testlog-files`), skill names in `R2_ADDITIONAL`/test fixtures. These are
  live contracts in Mistral AI Studio (schedules, skills); renaming would break them
  until redeployed.
- **Tier 3 — keep:** the `Test Log` sheet name in the workbook and its
  `GITHUB_LOG_SHEET` default; the `Test ID` column concept (`test_id`, `next_test_id`,
  `existing_test_ids`, `NewTestEntry`) — workbook contracts, out of scope.
- **Archive:** `archive/` files are historical records; do not touch.

## Naming mapping

| Old | New |
|---|---|
| `DownloadTestLog` / `...Input` / `...Output` | `DownloadQaRecords` / `...Input` / `...Output` |
| `ReadTestLogInput`, `read_testlog` | `ReadQaRecordsInput`, `read_qa_records` |
| `CommitTestLogInput`, `commit_testlog` | `CommitQaRecordsInput`, `commit_qa_records` |
| `VerifyTestLogInput`, `verify_testlog` | `VerifyQaRecordsInput`, `verify_qa_records` |
| `PublishTestLogFileInput`, `publish_testlog_file` | `PublishQaRecordsFileInput`, `publish_qa_records_file` |
| `PurgeOldTestLogFilesInput`, `purge_old_testlog_files` | `PurgeOldQaRecordsFilesInput`, `purge_old_qa_records_files` |
| `PurgeTestLogFiles` / `...Input` | `PurgeQaRecordsFiles` / `...Input` |
| `SyncTestLogToR2` / `...Input` / `...Output` | `SyncQaRecordsToR2` / `...Input` / `...Output` |
| module `testlog_workbook` | `qa_records_workbook` |
| module `download_testlog` | `download_qa_records` |
| module `sync_testlog_to_r2` | `sync_qa_records_to_r2` |
| test files `test_<...>testlog<...>.py` | `test_<...>qa_records<...>.py` |
| prose "test-log workbook/worker" | "QA records workbook/worker" |
| fake URL `TestLog.xlsx` in tests | `QaRecords.xlsx` |

## Constraints

- Local session: file edits only, no git state changes (plain `mv`, not `git mv`).
- README.md must stay in sync with the code (repo rule).
- Hyphenated name strings must not be altered by the rename script.

## Acceptance criteria

1. All 82 worker tests pass (`bash tools/uv.sh run --all-packages pytest apps/worker`).
2. No tier-1 `testlog` identifiers remain; remaining matches are only hyphenated
   tier-2 name strings, the `Test Log` sheet name, and `test_id`-family workbook fields.
3. Root README.md and tests/README.md reference the new identifier and file names.
4. SPEC.md / IMPLEMENTATION_PLAN.md archived with completion-date midfix.

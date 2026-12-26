# IMPLEMENTATION PLAN — testlog → qa_records rename (tier 1)

## Order of work

1. **Identifier rename script** (Python, word-boundary regex, longest-first) over:
   - `workflow/apps/worker/src/worker/workflows/*.py`
   - `workflow/apps/worker/tests/*.py`
   - `workflow/apps/worker/tests/README.md`
   - `README.md` (root)
   Patterns: test-file name tokens first (plain), then PascalCase classes, then
   snake_case functions/modules (word-boundary), then the `TestLog.xlsx` fake URL.
   Hyphenated tier-2 strings are never matched (different characters).
2. **File renames** with plain `mv` (no `git mv` — local session rule):
   - `src/.../workflows/download_testlog.py` → `download_qa_records.py`
   - `src/.../workflows/sync_testlog_to_r2.py` → `sync_qa_records_to_r2.py`
   - `src/.../workflows/testlog_workbook.py` → `qa_records_workbook.py`
   - `tests/test_download_testlog.py` → `test_download_qa_records.py`
   - `tests/test_sync_testlog_to_r2.py` → `test_sync_qa_records_to_r2.py`
   - `tests/test_purge_testlog_files.py` → `test_purge_qa_records_files.py`
   - `tests/test_publish_testlog_file.py` → `test_publish_qa_records_file.py`
3. **Prose pass:** re-grep all `testlog`/`test_log`/`test-log` variants; rewrite
   remaining prose ("test-log workbook" → "QA records workbook", etc.) in docstrings
   and READMEs. Verify every remaining match is an allowed tier-2/3 string.
4. **Verify:** run the full worker test suite; fix any failure.
5. **README sync:** confirm root README.md and tests/README.md match the new names.
6. **Archive:** move SPEC.md / IMPLEMENTATION_PLAN.md to `archive/` with
   `.<yyyymmdd>` midfix.

## Verification steps

- `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker` → 82 passed.
- `grep -rni "testlog\|test_log\|test-log"` over repo (excl. `.venv`, `archive/`)
  → only hyphenated name strings, `Test Log` sheet, `test_id` family remain.
- `nx run worker:semgrep` if `nx` is available (it was not earlier in this session).

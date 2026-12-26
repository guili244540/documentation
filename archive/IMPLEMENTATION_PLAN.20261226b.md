# IMPLEMENTATION PLAN — module file renames to qa_records theme

## Order of work

1. **Replacement script** (Python) over `src/worker/workflows/*.py`, `tests/*.py`,
   `tests/README.md`, root `README.md`, `workflow/.env.example`:
   - `test_update_github_log` → `test_update_qa_records` (plain, first)
   - `github_log_client` → `qa_records_client` (word-boundary)
   - `update_github_log` → `update_qa_records` (word-boundary; lowercase only,
     so `UpdateGitHubLog` classes and hyphenated `update-github-log` strings untouched)
2. **File renames** (plain `mv`):
   - `src/.../workflows/github_log_client.py` → `qa_records_client.py`
   - `src/.../workflows/update_github_log.py` → `update_qa_records.py`
   - `tests/test_update_github_log.py` → `test_update_qa_records.py`
3. **Verify:** full worker test suite (82 tests); final grep for old tokens.
4. **Archive:** move SPEC/PLAN to `archive/` as `SPEC.20261226b.md` /
   `IMPLEMENTATION_PLAN.20261226b.md`.

## Verification steps

- `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker` → 82 passed.
- `grep -rn "github_log_client\|update_github_log"` repo-wide (excl. `.venv`,
  `.git`, `archive/`) → no hits.

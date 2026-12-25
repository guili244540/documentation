# IMPLEMENTATION_PLAN — Split GitHub-client and workbook helpers out of update_github_log.py

## File-by-file changes

1. `github_log_client.py` (new) — the six GitHub HTTP helpers, verbatim, extracted
   from `update_github_log.py` by script (no manual transcription).
2. `testlog_workbook.py` (new) — the workbook constants and seven helpers,
   verbatim; `NewTestEntry` imported under `TYPE_CHECKING` only.
3. `update_github_log.py` — remove the two blocks, add the two re-exporting
   import blocks, drop now-unused imports (`parsedate_to_datetime`,
   `TYPE_CHECKING`/`httpx`).
4. No test changes.
5. Archive SPEC/IMPLEMENTATION_PLAN as `archive/SPEC.20261225f.md` and
   `archive/IMPLEMENTATION_PLAN.20261225f.md`.

## Order of work

1. Extract and write the two new modules.
2. Rewrite the main module's imports and remove the moved blocks.
3. Run `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker`.
4. Archive spec/plan.

## Verification steps

- `python -c "import worker.workflows.update_github_log"` succeeds (no cycles).
- 82 tests pass.
- `wc -l` shows the main module reduced by ~250 lines.

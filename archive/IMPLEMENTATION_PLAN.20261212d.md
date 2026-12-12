# IMPLEMENTATION PLAN — Rename `R2_DATA_TO_BACKUP` to `R2_ADDITIONAL`

1. `sed` rename in `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`,
   `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`, `workflow/.env.example`,
   `README.md`: `R2_DATA_TO_BACKUP` → `R2_ADDITIONAL`, `r2_data_to_backup_not_json` →
   `r2_additional_not_json`, `r2_data_to_backup_not_an_object` →
   `r2_additional_not_an_object`, secret `r2_data_to_backup` → `r2_additional`.
   Leave `archive/*.20261212c.md` untouched (historical record).
2. Verify: grep shows no old name outside `archive/`; full suite → 46 passed.
3. Vibe skill: `write_skill` on `sync-testlog-to-r2` with the renamed references (v3).
4. Wrap-up: move `SPEC.md`/`IMPLEMENTATION_PLAN.md` to `archive/SPEC.20261212d.md` /
   `archive/IMPLEMENTATION_PLAN.20261212d.md`; commit and push `filesR2` (updates PR #5).

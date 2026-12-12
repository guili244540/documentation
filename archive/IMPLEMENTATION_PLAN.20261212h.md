# IMPLEMENTATION PLAN — Timestamped backup folders (bkYYYYMMDDHHMISS) for sync-testlog-to-r2

1. `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`
   - Add a module-level time seam `_backup_prefix_now() -> str` returning
     `"bk" + datetime.now(UTC).strftime("%Y%m%d%H%M%S")` (tests monkeypatch this).
   - Add activity `r2-backup-prefix` (name `r2-backup-prefix`, short timeout, no retry
     needed — pure clock read) returning the prefix string; call it first in
     `SyncTestLogToR2.run`.
   - `R2UploadInput` gains `backup_prefix: str`; `r2_upload_testlog` computes
     `key = f"{params.backup_prefix}/{cfg['object_key'] or params.file_name}"` — or, per
     decision D2, `cfg["object_key"]` verbatim when set (see SPEC).
   - `BackupSkillsInput` gains `backup_prefix: str`; `r2_backup_skills` builds keys as
     `f"{params.backup_prefix}/{folder}/{name}.md"` and
     `f"{params.backup_prefix}/{folder}/{name}/assets/{path}"`.
   - `SyncTestLogToR2Output` gains `r2_backup_prefix: str`; `r2_key` is the full key.
   - Update the module docstring run-shape to describe the `bk<ts>/` layout.
2. `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`
   - Monkeypatch the time seam to a fixed value (e.g. `bk20261212221500`) in
     `install_fake_r2`/a new fixture; update existing key assertions to
     `bk20261212221500/...`.
   - New tests: prefix format `^bk\d{14}$`; one run → single prefix shared by workbook and
     skills; `R2_OBJECT_KEY` override behavior per D2; workflow-level test asserts
     `r2_backup_prefix` and full `r2_key` in the output; skills assets under the prefix.
3. `README.md`
   - Update the `sync-testlog-to-r2` run-shape paragraph (fixed key →
     `bkYYYYMMDDHHMISS/<file>`; skills at `bkYYYYMMDDHHMISS/<destfolder>/<name>.md`).
   - Update the test-matrix rows for the changed/new tests.
   - Env-var table unchanged (no new env var).
4. Verify: `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker -q`.
5. Wrap-up (after owner approval of SPEC/PLAN and the implementation): move
   `SPEC.md` / `IMPLEMENTATION_PLAN.md` to `archive/SPEC.<yyyymmdd>h.md` /
   `archive/IMPLEMENTATION_PLAN.<yyyymmdd>h.md`; commit and push `filesR2`.

# IMPLEMENTATION_PLAN — Shorten sync_testlog_to_r2.py

## File-by-file changes

1. `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`
   - Replace the long module docstring with a short summary + README pointer.
   - Add `_r2_context()` and `_upload_object()` helpers; use them in
     `r2_prune_backups` (or its new home), `r2_backup_files`, `r2_backup_envvars`,
     `r2_backup_skills`.
   - Remove the prune code (moved to `r2_prune.py`); import what the workflow
     entrypoint needs (`r2_prune_backups`, `PruneBackupsInput`).
2. `workflow/apps/worker/src/worker/workflows/r2_prune.py` (new)
   - `PruneBackupsInput`, `PruneBackupsResult`, `_TS_FORMAT`, `_ONE_WEEK`,
     `_ONE_YEAR`, `_parse_ts`, `_folders_to_delete`, `r2_prune_backups`, using the
     shared helpers imported from `sync_testlog_to_r2` (or defined locally to avoid
     a circular import — decide after checking import direction; preferred:
     helpers stay in `sync_testlog_to_r2` and `r2_prune` imports them, since
     `sync_testlog_to_r2` imports `r2_prune` only for the activity — circular, so
     instead put shared low-level helpers in `r2_prune`? No: cleanest is helpers in
     `sync_testlog_to_r2` and `r2_prune` does NOT import them; give `r2_prune` its
     own use via importing from sync module would be circular. Resolution: move
     `_r2_config`, `_r2_client`, `_r2_error_detail`, `_backup_config` and friends
     stay put; `r2_prune.py` imports them from `sync_testlog_to_r2` is circular only
     if sync imports r2_prune at module level. Avoid by having sync import prune
     lazily inside the workflow, or put shared helpers in a third small module
     `r2_common.py`. Choose `r2_common.py` for `_r2_config`/`_r2_client`/
     `_r2_error_detail`/`_backup_*`/`_r2_context`/`_upload_object`; both modules
     import from it. Update test patch targets accordingly.)
3. `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`
   - Update monkeypatch targets from `sync_testlog_to_r2.<seam>` to the new module
     (`r2_common.<seam>` / `r2_prune.<seam>`) where the code moved.
4. Archive SPEC/IMPLEMENTATION_PLAN as `archive/SPEC.20261225d.md` and
   `archive/IMPLEMENTATION_PLAN.20261225d.md`.

## Order of work

1. Read the test file to map every monkeypatch target.
2. Create `r2_common.py` with the shared config/client/error/section helpers.
3. Create `r2_prune.py` with the prune logic.
4. Rewrite `sync_testlog_to_r2.py`: short docstring, imports, three backup
   activities using the helpers, workflow entrypoint.
5. Update tests' patch targets.
6. Run the test suite; iterate until 82 pass.
7. Archive spec/plan.

## Verification steps

- `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker` → 82 passed.
- `wc -l` on the three modules shows the reduction.
- `git diff --stat` touches only intended files.

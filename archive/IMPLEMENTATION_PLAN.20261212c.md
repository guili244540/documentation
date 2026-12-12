# IMPLEMENTATION PLAN — Extend `sync-testlog-to-r2` to back up Vibe skills to R2 via `R2_DATA_TO_BACKUP`

1. `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`
   - `_skills_backup_config(cfg)`: parse `R2_DATA_TO_BACKUP` JSON; validate; return
     `{"names", "bucket", "folder"}` or `None` when unset/empty/no `skill` key. Errors
     non-retryable (`r2_data_to_backup_not_json`, `r2_backup_origin_unsupported:<o>`,
     `r2_backup_skill_list_invalid`).
   - `_skills_client()`: `SKILLS_API_KEY` → `mistral_client_with_api_key`, else
     `FILES_API_KEY`, else `mistral_client()` (mirror `_files_client`).
   - `_fetch_skill(client, name)`: paginate `beta.skills.list_async`, match by name,
     `beta.skills.get_async(skill_id=...)` latest; return None when absent.
   - `_skill_to_markdown(skill)`: frontmatter (name/description/version/sharing/aliases/notes)
     + body; `_skill_assets(skill)`: path → text.
   - New activity `r2-backup-skills` (`BackupSkillsInput`/`BackupSkillsResult`):
     per name, upload `<folder>/<name>.md` (text/markdown) and any assets to `bucket`;
     per-skill failures → `failed` list, run continues. Retry 3 / backoff 2.0, no GitHub
     rate limit.
   - `SyncTestLogToR2.run()` calls `r2_backup_skills` after `r2_upload_testlog`;
     `SyncTestLogToR2Output` gains `skills_backed_up: list[str] = []`,
     `skills_failed: list[str] = []`.
2. `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`
   - `FakeSkillsAPI` (list/get over a name→skill map, optional per-name failure) +
     `install_fake_skills` (monkeypatch `_skills_client`, set `SKILLS_API_KEY`).
   - New tests: unset var → empty; valid config → objects at `skill/<name>.md` in
     `destbucket`, bodies present, assets uploaded; invalid JSON / bad origin / bad list
     → non-retryable; unknown skill and fetch failure → `skills_failed`, run succeeds;
     workflow-level: `skills_backed_up`/`skills_failed` in the result.
3. `workflow/.env.example`: declare `R2_DATA_TO_BACKUP=` and `SKILLS_API_KEY=` (names only).
4. `README.md`: extend the `sync-testlog-to-r2` bullet (skills backup, env var, format,
   destbucket/destfolder), env-var table row for `R2_DATA_TO_BACKUP`, test count + new rows.
5. Vibe skill: `write_skill` on `sync-testlog-to-r2` (new version) — report
   `skills_backed_up`/`skills_failed`, note the `R2_DATA_TO_BACKUP` config.
6. Verify: `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker -q`.
7. Wrap-up: move `SPEC.md`/`IMPLEMENTATION_PLAN.md` to `archive/SPEC.20261212c.md` /
   `archive/IMPLEMENTATION_PLAN.20261212c.md`; commit and push `filesR2` (updates PR #5).

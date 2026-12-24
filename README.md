# Chat quality log
A place to keep track and evaluate our chat for reuse.

## Contents

- `Response Repository Matrix.xlsx` — the test log: one row per tested question/answer, with quality rating, error category, correction level and the final human-edited answer.
- `TestLog.xlsx` — an earlier log workbook.
- `workflow/` — the Mistral Workflows app (`update-github-log`) that maintains the matrix from a chat.

## The workflow app (`workflow/`)

**Goal.** Let a chat agent record each new prompt/answer test in `Response Repository Matrix.xlsx` in this repository — and hand out the current workbook as a download — without anyone needing GitHub access of their own. The credential lives in the workspace secret `githubtoken`, bound as `GITHUB_TOKEN` at deploy time, never in the conversation or the code.

**How it works.** `workflow/apps/worker` is a Python worker serving four workflows:

- `update-github-log` — appends a new row to the `Test Log` sheet, or updates an existing `Test ID` row in place (`update_existing`); `dry_run` plans the change without committing. Run shape: `read_testlog` (GET the workbook) → dry-run gate → `commit_testlog` (edit with openpyxl, PUT using the blob sha as an optimistic lock) → `verify_testlog` (GET the file back and confirm the row landed).
- `download-testlog` — read-only sibling that returns the file name, blob sha, size and the existing/next Test IDs plus the Files API `file_id` and `signed_url`, through the same `read_testlog` activity, so the chat can offer the workbook as a download via the signed URL.
- `purge-testlog-files` — retention cron (runs every 10 min on a schedule created through the Workflows schedules API at deploy time, not via `@workflow.define`): deletes the worker's own Files API uploads older than 30 min, so a published workbook lives at most ~40 min. The registry of uploaded ids is process-local: after a worker restart it is empty, so uploads from before the restart are orphaned — the purge only ever deletes ids in its own registry, never other files, so those orphans live until manual deletion.
- `sync-testlog-to-r2` — standalone backup of configured repo files and workspace skills to Cloudflare R2, independent of `update-github-log` (start it on demand, or on a schedule). Everything is driven by the `R2_ADDITIONAL` env var (required — it is the only source of backup destinations), e.g. `{"file": {"origin": "gitrepo", "list": ["Response Repository Matrix.xlsx", "README.md"], "destbucket": "docs", "destfolder": "bk", "destsubfolder": "files"}, "skill": {"origin": "aiskill", "list": ["update-github-log"], "destbucket": "docs", "destfolder": "bk", "destsubfolder": "skill"}, "envvar": {"origin": "mistral workflows", "list": ["GITHUB_LOG_OWNER"], "destbucket": "docs", "destfolder": "bk", "destsubfolder": "env"}, "envvarnodisplay": {"origin": "mistral workflows", "list": ["GITHUB_TOKEN"], "destbucket": "docs", "destfolder": "bk", "destsubfolder": "env"}}`. Each section is optional but at least one is required; `destbucket` is required per section, so the backups are independent and may target different buckets and roots; `destfolder` is the backup root (default `bk`) and `destsubfolder` the folder inside the run's timestamped folder (default none for files, `skills` for skills, `env` for env vars). Duplicate list entries are backed up once (first occurrence wins, per section); unknown sections (e.g. `cfudatabase`) are ignored. Every run writes under `<destfolder>/<ts>/`, where `<ts>` is the 14-digit UTC timestamp `YYYYMMDDHHMISS` minted once per run by the `r2-backup-timestamp` activity so the workflow stays deterministic. Run shape: `r2-backup-timestamp` → `r2-prune-backups` (retention pruning of every distinct configured `(destfolder, destbucket)` target in its own bucket: folders older than 1 year are deleted; folders older than 1 week survive only as the newest folder of each calendar month; newer folders are all kept; best-effort, reported via `pruned_folders`/`pruned_objects`/`prune_errors` in the output) → `r2-backup-files` (GET each `file.list` repo path from GitHub through the shared `update-github-log` configuration and boto3 `put_object` it to `<destfolder>/<ts>/<destsubfolder>/<path>` in `file.destbucket`) → `r2-backup-envvars` (write each `envvar`/`envvarnodisplay` variable as one `text/plain` object at `<destfolder>/<ts>/<destsubfolder>/<VARIABLE>` in the section's `destbucket`: full value for `envvar`, last 3 characters for `envvarnodisplay`; missing → `Not found`, empty → `empty` (full markers, also for secrets); JSON object/array values pretty-printed) → `r2-backup-skills` (back each `skill.list` skill up as `<destfolder>/<ts>/<destsubfolder>/<name>.md` in SKILL.md form — restorable via `write_skill` — plus assets under `.../<name>/assets/`, in `skill.destbucket`). File, env var and skill backups are best-effort per item: failures are reported in `files_failed`/`envvars_failed`/`skills_failed` as `<path>:<reason>` / `<name>:<reason>` (reasons `not_found`, `no_definition`, `github_http_<status>`, `github_api_unavailable`, `r2_upload_failed:<detail>` or the error class) and do not fail the run; configuration errors and GitHub auth errors (401/403) are non-retryable. The output carries `backup_ts`, `files_backed_up` (one entry per file with `path`/`bucket`/`key`/`blob_sha`/`size_bytes`), `files_failed`, `envvars_backed_up` (one entry per variable with `name`/`bucket`/`key`/`note` — `note` flags `empty`/`Not found`), `envvars_failed`, `skills_backed_up`, `skills_failed` and the prune fields. Variable contents and credentials never appear in the output. The R2 credentials are bound at deploy time as `R2_*` env vars from workspace secrets and read inside the activities only; skills are fetched with the same workspace API key as the Files API (`FILES_API_KEY`).

**Design rules.**

- Workflow code stays deterministic.
- Repo, path, branch, sheet and header row are worker configuration.
- Columns are matched by header name and categorical fields are validated against the `Lists` sheet, so extra or reordered columns do not break the append.

**Layout and tests.** Workflow definitions and activities live in `workflow/apps/worker/src/worker/workflows/`; tests run against a mocked GitHub API in `workflow/apps/worker/tests/` (`cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker`). The worker image is built from `workflow/deploy/docker/Dockerfile.worker`; app wiring is in `workflow/mistral.json`.

### Worker test suite

82 tests, all passing (`82 passed`). "Workflow" tests run the full workflow in Temporal's time-skipping test environment; "activity" tests call the activity directly against a fake Files API; "entrypoint" tests exercise the worker process's signal handling.

| # | Test | File | Level | Purpose | What it verifies |
|---|------|------|-------|---------|------------------|
| 1 | test_download_returns_current_workbook | test_download_testlog.py | workflow | Download workflow happy path | Returns file name, blob sha, next_test_id=2, existing ids, size; no base64_content in the result; nothing written back |
| 2 | test_download_writes_nothing | test_download_testlog.py | workflow | Download is read-only | No PUT payloads to GitHub |
| 3 | test_download_output_carries_file_id | test_download_testlog.py | workflow | Download output includes published file | file_id/signed_url present, token never leaks into them, one upload with purpose=ocr, visibility=workspace |
| 4 | test_download_output_has_empty_file_id_when_upload_fails | test_download_testlog.py | workflow | Graceful degradation when upload fails | file_id/signed_url empty and no inline base64 fallback in the result |
| 5 | test_sigterm_cancels_the_worker_so_its_teardown_runs | test_graceful_shutdown.py | entrypoint | SIGTERM triggers clean shutdown | Worker main() reaches run_worker and its teardown runs on SIGTERM |
| 6 | test_upload_returns_file_id_and_signed_url | test_publish_testlog_file.py | activity | publish_testlog_file happy path | file_id + signed URL returned, token not leaked, upload params correct, file registered for purge |
| 7 | test_every_call_uploads_a_fresh_copy | test_publish_testlog_file.py | activity | No upload caching | Two calls with same bytes produce file-1 and file-2, 2 uploads, no eager deletion, both registered |
| 8 | test_signed_url_failure_keeps_the_file_id | test_publish_testlog_file.py | activity | Signed-URL failure is non-fatal | file_id kept, signed_url empty, still registered for purge |
| 9 | test_upload_failure_returns_empty_and_registers_nothing | test_publish_testlog_file.py | activity | Upload failure path | Empty PublishedFile, registry untouched; later retry succeeds and registers |
| 10 | test_files_client_prefers_the_files_api_key | test_publish_testlog_file.py | activity | Auth selection for Files API | FILES_API_KEY preferred; falls back to service-account token |
| 11 | test_purge_deletes_only_registered_entries_older_than_5_min | test_purge_testlog_files.py | activity | Retention purge core rule | Only the registered stale id deleted; fresh entry kept |
| 12 | test_purge_with_empty_registry_deletes_nothing | test_purge_testlog_files.py | activity | Post-restart safety | Empty registry deletes nothing; purge never guesses via files.list |
| 13 | test_purged_file_is_reuploaded_on_next_publish | test_purge_testlog_files.py | activity | Purge-then-publish cycle | Stale file purged; next publish uploads a fresh copy instead of referencing the purged id |
| 14 | test_purge_treats_a_404_delete_as_already_gone | test_purge_testlog_files.py | activity | Idempotent purge | 404 on delete counts as purged; entry removed from registry |
| 15 | test_failed_delete_keeps_the_entry_for_the_next_tick | test_purge_testlog_files.py | activity | Retry on delete failure | Failed delete returns 0 and keeps the registry entry for the next tick |
| 16 | test_a_second_stop_signal_does_not_cut_the_teardown_short[Ctrl+C, then dev] | test_repeated_stop_signals.py | entrypoint | Repeated SIGINT | Second stop signal doesn't interrupt drain |
| 17 | test_a_second_stop_signal_does_not_cut_the_teardown_short[mistral apps dev, then dev] | test_repeated_stop_signals.py | entrypoint | SIGTERM then SIGINT | Teardown drain completes despite second signal |
| 18 | test_a_second_stop_signal_does_not_cut_the_teardown_short[SIGINT, then SIGTERM] | test_repeated_stop_signals.py | entrypoint | SIGINT then SIGTERM | Teardown drain completes despite second signal |
| 19 | test_dry_run_writes_nothing | test_update_github_log.py | workflow | dry_run mode | Computes test_id but commit_sha is None and no PUT payload |
| 20 | test_appends_next_test_id_and_verifies | test_update_github_log.py | workflow | Append happy path | Next id assigned, row appended with canonicalised team and Yes/No vocabulary, dropdowns rebuilt, verified=True |
| 21 | test_explicit_test_id_is_used | test_update_github_log.py | workflow | Caller-supplied test id | test_id 7 used as given |
| 22 | test_duplicate_test_id_fails_the_run | test_update_github_log.py | workflow | Duplicate id rejected | "Test ID 1 already exists" error, nothing written |
| 23 | test_quality_rating_is_validated | test_update_github_log.py | workflow | Input validation | quality=9 rejected, nothing written |
| 24 | test_unknown_service_team_is_rejected | test_update_github_log.py | workflow | Team whitelist | Unknown team raises invalid_service_team, nothing written |
| 25 | test_missing_headers_fail_the_read | test_update_github_log.py | workflow | Sheet structure check | Wrong headers raise unexpected_sheet_structure |
| 26 | test_update_existing_test_id_fills_fields_in_place | test_update_github_log.py | workflow | Update-in-place mode | Existing row edited in place (row count unchanged), omitted fields preserved |
| 27 | test_update_requires_existing_explicit_test_id | test_update_github_log.py | workflow | Update mode preconditions | Unknown id raises "not found"; missing id requires explicit test_id |
| 28 | test_committed_output_carries_file_id | test_update_github_log.py | workflow | Output points at post-commit blob | file_id is file-2 (post-verify upload), 2 uploads total, no eager deletion, both registered for purge |
| 29 | test_files_backed_up_under_timestamp_prefix | test_sync_testlog_to_r2.py | activity | File backup happy path (2 files) | Both `file.list` paths uploaded to `bk/<ts>/files/<path>` in `destbucket`, xlsx/markdown content types, blob sha/size in result, credentials never in result |
| 30 | test_backup_timestamp_matches_format | test_sync_testlog_to_r2.py | activity | r2-backup-timestamp clock read | `ts` matches 14 digits (YYYYMMDDHHMISS) |
| 31 | test_content_type_falls_back_to_octet_stream | test_sync_testlog_to_r2.py | activity | Unknown file extension | `application/octet-stream` content type |
| 32 | test_destfolder_sets_backup_root | test_sync_testlog_to_r2.py | activity | Custom `destfolder` | Keys land under `backups/<ts>/...` instead of `bk/<ts>/...` |
| 33 | test_file_defaults_root_bk_and_no_subfolder | test_sync_testlog_to_r2.py | activity | Missing `destfolder`/`destsubfolder` (file) | Defaults: root `bk`, no subfolder → `bk/<ts>/<path>` |
| 34 | test_file_section_absent_returns_empty | test_sync_testlog_to_r2.py | activity | No `file` section | Empty result, no uploads |
| 35 | test_missing_r2_credentials_fail_non_retryable | test_sync_testlog_to_r2.py | activity | Missing R2 env vars | `r2_not_configured`, non-retryable, nothing uploaded |
| 36 | test_missing_r2_additional_is_non_retryable | test_sync_testlog_to_r2.py | activity | Missing `R2_ADDITIONAL` | `r2_not_configured`, non-retryable |
| 37 | test_no_backup_section_is_non_retryable | test_sync_testlog_to_r2.py | activity | `R2_ADDITIONAL` without file/skill section | `r2_not_configured`, non-retryable |
| 38 | test_non_https_endpoint_is_rejected | test_sync_testlog_to_r2.py | activity | Endpoint must be https | `r2_endpoint_url_not_https`, non-retryable |
| 39 | test_missing_destbucket_is_non_retryable | test_sync_testlog_to_r2.py | activity | Missing file `destbucket` | `r2_backup_destbucket_not_configured:file`, non-retryable |
| 40 | test_file_origin_unsupported_is_non_retryable | test_sync_testlog_to_r2.py | activity | file `origin` != gitrepo | `r2_backup_origin_unsupported:<o>`, non-retryable |
| 41 | test_file_list_invalid_is_non_retryable | test_sync_testlog_to_r2.py | activity | file `list` not a string list | `r2_backup_file_list_invalid`, non-retryable |
| 42 | test_invalid_backup_json_is_non_retryable | test_sync_testlog_to_r2.py | activity | Malformed `R2_ADDITIONAL` | `r2_additional_not_json`, non-retryable |
| 43 | test_backup_config_not_an_object_is_non_retryable | test_sync_testlog_to_r2.py | activity | `R2_ADDITIONAL` not an object | `r2_additional_not_an_object`, non-retryable |
| 44 | test_missing_file_is_recorded_not_found | test_sync_testlog_to_r2.py | activity | File 404 on GitHub | Recorded as `<path>:not_found` in `files_failed`, other files still backed up |
| 45 | test_github_http_error_is_recorded_per_file | test_sync_testlog_to_r2.py | activity | GitHub 500 on one file | Recorded as `<path>:github_http_500`, run not failed |
| 46 | test_github_network_error_is_recorded_per_file | test_sync_testlog_to_r2.py | activity | GitHub unreachable | Recorded as `<path>:github_api_unavailable`, nothing uploaded |
| 47 | test_github_auth_error_fails_non_retryable | test_sync_testlog_to_r2.py | activity | GitHub auth/scope errors (401/403) | Non-retryable raise — affects every file, not just one |
| 48 | test_r2_client_error_is_recorded_per_file | test_sync_testlog_to_r2.py | activity | R2 403 on upload | Recorded as `<path>:r2_upload_failed:AccessDenied(403)`, run not failed |
| 49 | test_r2_server_error_is_recorded_per_file | test_sync_testlog_to_r2.py | activity | R2 503 on upload | Recorded per file as `r2_upload_failed:ServiceUnavailable(503)`, run completes |
| 50 | test_no_skill_section_returns_empty | test_sync_testlog_to_r2.py | activity | No `skill` section | Empty result, no R2 calls |
| 51 | test_backs_up_configured_skills | test_sync_testlog_to_r2.py | activity | Skill backup happy path | `bk/<ts>/skill/<name>.md` in `destbucket`, SKILL.md content + assets, credentials not in result |
| 52 | test_skill_destbucket_and_root_override | test_sync_testlog_to_r2.py | activity | Custom skill `destbucket`/`destfolder` | Skills land in the other bucket under `backups/<ts>/` — independent of the file section |
| 53 | test_skill_defaults_root_bk_and_subfolder_skills | test_sync_testlog_to_r2.py | activity | Missing `destfolder`/`destsubfolder` (skill) | Defaults: root `bk`, subfolder `skills` |
| 54 | test_missing_skill_destbucket_is_non_retryable | test_sync_testlog_to_r2.py | activity | Missing skill `destbucket` | `r2_backup_destbucket_not_configured:skill`, non-retryable |
| 55 | test_unsupported_origin_is_non_retryable | test_sync_testlog_to_r2.py | activity | skill `origin` != aiskill | `r2_backup_origin_unsupported:<o>`, non-retryable |
| 56 | test_invalid_skill_list_is_non_retryable | test_sync_testlog_to_r2.py | activity | skill `list` not a string list | `r2_backup_skill_list_invalid`, non-retryable |
| 57 | test_unknown_skill_is_recorded_as_failed | test_sync_testlog_to_r2.py | activity | Skill not found | Recorded as `<name>:not_found` in `skills_failed`, other skills still backed up |
| 58 | test_skill_fetch_failure_is_recorded_not_raised | test_sync_testlog_to_r2.py | activity | Skills API error | Recorded in `skills_failed`, run succeeds (best-effort) |
| 59 | test_skill_without_definition_is_recorded_not_crashing | test_sync_testlog_to_r2.py | activity | Skill returned without `definition` | Recorded as `<name>:no_definition`, no `AttributeError`, nothing uploaded |
| 60 | test_prune_deletes_over_one_year_and_keeps_monthly_snapshots | test_sync_testlog_to_r2.py | activity | r2-prune-backups retention | >1 year folders deleted; 1 week–1 year reduced to newest per calendar month; ≤1 week all kept; non-timestamp segments and the current run folder untouched |
| 61 | test_prune_keeps_newest_folder_of_each_previous_month_within_one_year | test_sync_testlog_to_r2.py | activity | Monthly snapshot selection | Of several folders in one month only the newest survives |
| 62 | test_prune_covers_distinct_roots_and_buckets | test_sync_testlog_to_r2.py | activity | Multiple (root, bucket) targets | Each configured `destfolder` root pruned in its own section's bucket |
| 63 | test_prune_list_failure_is_reported_not_raised | test_sync_testlog_to_r2.py | activity | Prune list error | Recorded in `errors` as `list:<root>:<detail>`, nothing deleted, run not failed |
| 64 | test_prune_delete_failure_is_reported_not_raised | test_sync_testlog_to_r2.py | activity | Prune delete error | Recorded in `errors` as `delete:<root>/<ts>:<detail>`, folder not counted as deleted |
| 65 | test_prune_missing_config_is_non_retryable | test_sync_testlog_to_r2.py | activity | Missing R2 env vars on prune | `r2_not_configured`, non-retryable |
| 66 | test_sync_backs_up_configured_files_and_skills | test_sync_testlog_to_r2.py | workflow | Sync happy path (files + skills) | `backup_ts`, `files_backed_up` entries with key/bucket/blob sha, skills backed up, one timestamped folder per run, no credentials in the result |
| 67 | test_sync_reports_file_failures | test_sync_testlog_to_r2.py | workflow | File 404 during sync | Run completes; `files_failed` lists `<path>:not_found`, other files backed up |
| 68 | test_sync_r2_failure_is_recorded_not_raised | test_sync_testlog_to_r2.py | workflow | R2 403 during sync | Run completes; `files_failed` records `r2_upload_failed:AccessDenied(403)` per file |
| 69 | test_sync_prunes_old_backups_before_uploading | test_sync_testlog_to_r2.py | workflow | Sync workflow with old backups present | Ancient `bk/<ts>/` folder pruned before the upload; current run folder kept; `pruned_folders`/`pruned_objects` in the result |
| 70 | test_envvars_backed_up_full_values | test_sync_testlog_to_r2.py | activity | envvar backup happy path | Full values written to `bk/<ts>/env/<VARIABLE>` as `text/plain` in `destbucket` |
| 71 | test_envvar_json_value_is_pretty_printed | test_sync_testlog_to_r2.py | activity | JSON env var values | Objects/arrays pretty-printed (indent 2); scalars and non-JSON stay raw |
| 72 | test_envvarnodisplay_backs_up_last_three_chars | test_sync_testlog_to_r2.py | activity | Secret truncation | Only last 3 chars stored (shorter values whole); full value never in result |
| 73 | test_envvar_missing_and_empty_markers | test_sync_testlog_to_r2.py | activity | Missing/empty variables | Content `Not found` / `empty`, flagged in output `note` |
| 74 | test_envvarnodisplay_markers_are_not_truncated | test_sync_testlog_to_r2.py | activity | Secret markers | `Not found`/`empty` written in full, not truncated to 3 chars |
| 75 | test_envvar_duplicates_are_skipped | test_sync_testlog_to_r2.py | activity | Duplicate env var entries | Backed up once (first occurrence wins) |
| 76 | test_envvar_sections_absent_return_empty | test_sync_testlog_to_r2.py | activity | No envvar sections | Empty result |
| 77 | test_envvar_r2_failure_is_recorded_per_variable | test_sync_testlog_to_r2.py | activity | R2 failure on env var | Recorded as `<name>:r2_upload_failed:<detail>`, run not failed |
| 78 | test_envvar_origin_unsupported_is_non_retryable | test_sync_testlog_to_r2.py | activity | envvar `origin` != mistral workflows | `r2_backup_origin_unsupported:<o>`, non-retryable |
| 79 | test_skill_duplicates_are_skipped | test_sync_testlog_to_r2.py | activity | Duplicate skill entries | Backed up once (first occurrence wins) |
| 80 | test_sync_backs_up_envvars_and_ignores_unknown_sections | test_sync_testlog_to_r2.py | workflow | Sync with all sections + `cfudatabase` | Env vars backed up (secret truncated), unknown section ignored, no secret in result |
| 81 | test_prune_paginates_without_passing_none_continuation_token | test_sync_testlog_to_r2.py | activity | Prune pagination | First `list_objects_v2` call omits `ContinuationToken` (botocore rejects an explicit `None`); later pages pass the real token; multi-page prune succeeds with no errors |

Rows 16-18 are one test function parametrized over three signal pairs; row 47 is one test function parametrized over two auth statuses (82 tests total).

**Getting the workbook out — the supported approach:**

**Mistral Files API.** The worker uploads the workbook to the Mistral Files API, and both `download-testlog` and `update-github-log` return the upload's `file_id` and a pre-signed `signed_url` (the workbook bytes are not returned inline). Download the `signed_url` in chat. The link effectively expires within ~40 min because the `purge-testlog-files` cron deletes uploads older than 30 min.

## Deploying the worker on Mistral AI Studio

The worker runs as a managed Workflows deployment named `update-github-log-worker`. The settings below are the ones configured in Mistral Studio (Build → Workflows → Deployments → `update-github-log-worker`); only secret *names* are recorded here, never their values.

**Deployment settings**

| Setting | Value |
|---|---|
| App | `update-github-log` (wired in `workflow/mistral.json`) |
| Deployment | `update-github-log-worker` |
| Repository | `guili244540/documentation` |
| Branch | `filesCheck` (switch to `main` once merged) |
| Build directory | `workflow` |
| Dockerfile path | `deploy/docker/Dockerfile.worker` |
| Replicas | 1 |

**Environment variables (each bound to a workspace secret)**

| Environment variable | Workspace secret |
|---|---|
| `GITHUB_TOKEN` | `githubtoken` |
| `FILES_API_KEY` | `fileapikey` |
| `GITHUB_LOG_OWNER` | `githubblogowner` |
| `GITHUB_LOG_REPO` | `githublogrepo` |
| `R2_ACCESS_KEY_ID` | `r2_access_key_id` |
| `R2_SECRET_ACCESS_KEY` | `r2_secret_access_key` |
| `R2_ENDPOINT_URL` | `r2_endpoint_url` |
| `R2_ADDITIONAL` | `r2_additional` |

**Scheduled job**

| Setting | Value |
|---|---|
| Workflow | `purge-testlog-files` |
| Deployment | `update-github-log-worker` |
| Schedule spec | every 10 minutes |
| Status | Scheduled |

**How to deploy**

1. Create the workspace secrets (`githubtoken`, `fileapikey`, `githubblogowner`, `githublogrepo`, plus `r2_access_key_id`, `r2_secret_access_key`, `r2_endpoint_url`, `r2_additional` for the R2 backup) in the Mistral workspace. Values live only in the workspace secrets — never in this repo, the code, or a conversation. `R2_ADDITIONAL` holds no credentials, just the backup config JSON (required: it is the only source of backup destinations — buckets come from its per-section `destbucket`).
2. In Mistral Studio, open Build → Workflows → Deployments and create (or edit) the `update-github-log-worker` deployment with the repository, branch, build directory, Dockerfile path and replica count from the table above.
3. Bind the secrets as environment variables using the mapping table (`GITHUB_TOKEN=githubtoken`, and so on).
4. Create the scheduled job: workflow `purge-testlog-files` on this deployment, schedule spec every 10 minutes. The worker registers no schedules itself (`worker/entrypoints/worker.py` delegates that to the deployment init step), so without this schedule the Files API uploads are never purged and published workbooks live until manual deletion.
5. Deploy the branch. `purge-testlog-files` deletes the worker's own Files API uploads older than 30 min (`PURGE_MAX_AGE` in `update_github_log.py`), so a `signed_url` effectively dies within ~40 min (30 min retention + up to one 10-min tick).

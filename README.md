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
- `sync-testlog-to-r2` — standalone copy of the current workbook from GitHub to a Cloudflare R2 bucket, independent of `update-github-log` (start it on demand, or on a schedule). Every run writes under its own backup folder `bk/<ts>/`, where `<ts>` is the 14-digit UTC timestamp `YYYYMMDDHHMISS`, minted once per run by the `r2-backup-prefix` activity so the workflow stays deterministic. Run shape: `r2-backup-prefix` → `r2-prune-backups` (retention pruning of `bk/`: folders older than 1 year are deleted; folders older than 1 week survive only as the newest folder of each calendar month; newer folders are all kept; best-effort, reported via `pruned_folders`/`pruned_objects`/`prune_errors` in the output) → `read_testlog` (GET the workbook) → `r2-upload-testlog` (boto3 `put_object` to `bk/<ts>/<file name>` — an explicit `R2_OBJECT_KEY` is used verbatim, without the prefix — so each run keeps its own backup folder instead of overwriting the last one) → `r2-backup-skills` (optional: backs up the Vibe skills named in the `R2_ADDITIONAL` env var, e.g. `{"skill": {"origin": "aiskill", "list": ["update-github-log"], "destbucket": "docs", "destfolder": "bk", "destsubfolder": "skill"}}`, each as `bk/<ts>/<destsubfolder>/<name>.md` in SKILL.md form — restorable via `write_skill` — plus assets under `bk/<ts>/<destsubfolder>/<name>/assets/` (a legacy `destfolder` without `destsubfolder` still works as the subfolder name; the `bk/` root itself is hardcoded); best-effort, reported via `skills_backed_up`/`skills_failed` with reasons `not_found`, `no_definition` or the error class). The R2 credentials are bound at deploy time as `R2_*` env vars from workspace secrets and read inside the activity only; skills are fetched with the same workspace API key as the Files API (`FILES_API_KEY`).

**Design rules.**

- Workflow code stays deterministic.
- Repo, path, branch, sheet and header row are worker configuration.
- Columns are matched by header name and categorical fields are validated against the `Lists` sheet, so extra or reordered columns do not break the append.

**Layout and tests.** Workflow definitions and activities live in `workflow/apps/worker/src/worker/workflows/`; tests run against a mocked GitHub API in `workflow/apps/worker/tests/` (`cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker`). The worker image is built from `workflow/deploy/docker/Dockerfile.worker`; app wiring is in `workflow/mistral.json`.

### Worker test suite

55 tests, all passing (`55 passed`). "Workflow" tests run the full workflow in Temporal's time-skipping test environment; "activity" tests call the activity directly against a fake Files API; "entrypoint" tests exercise the worker process's signal handling.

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
| 29 | test_upload_puts_workbook_under_timestamp_prefix | test_sync_testlog_to_r2.py | activity | r2_upload_testlog happy path | put_object called with bucket, `bk/<ts>/<file name>` key, workbook bytes, xlsx content type; credentials never in the result |
| 30 | test_custom_object_key_is_used_verbatim_without_prefix | test_sync_testlog_to_r2.py | activity | R2_OBJECT_KEY override | Upload lands verbatim on the configured key, without the `bk/<ts>/` prefix |
| 31 | test_missing_config_fails_non_retryable | test_sync_testlog_to_r2.py | activity | Missing R2 env vars | `r2_not_configured`, non-retryable, nothing uploaded |
| 32 | test_non_https_endpoint_is_rejected | test_sync_testlog_to_r2.py | activity | Endpoint must be https | `r2_endpoint_url_not_https`, non-retryable |
| 33 | test_client_error_4xx_is_non_retryable | test_sync_testlog_to_r2.py | activity | Permanent R2 client error | 403 → `r2_upload_failed:AccessDenied(403)`, non-retryable |
| 34 | test_server_error_is_retryable | test_sync_testlog_to_r2.py | activity | Transient R2 server error | 503 → retryable so the activity retry policy applies |
| 35 | test_network_error_is_retryable | test_sync_testlog_to_r2.py | activity | R2 unreachable | Network error → retryable |
| 36 | test_sync_copies_served_workbook_to_r2 | test_sync_testlog_to_r2.py | workflow | Sync workflow happy path | Served workbook bytes uploaded to `bk/<ts>/<file name>`, blob sha/size/bucket/key/`r2_backup_prefix`/prune fields returned, no PUT to GitHub, no credentials in the result |
| 37 | test_sync_fails_when_r2_upload_fails | test_sync_testlog_to_r2.py | workflow | Sync workflow failure path | R2 403 fails the run with `r2_upload_failed`, GitHub untouched |
| 38 | test_no_backup_config_returns_empty | test_sync_testlog_to_r2.py | activity | No `R2_ADDITIONAL` set | Empty result, no R2 calls |
| 39 | test_backs_up_configured_skills | test_sync_testlog_to_r2.py | activity | Skill backup happy path | `bk/<ts>/<destsubfolder>/<name>.md` in `destbucket`, SKILL.md content + assets, credentials not in result |
| 40 | test_destbucket_falls_back_to_r2_bucket | test_sync_testlog_to_r2.py | activity | Missing destbucket/destsubfolder | Falls back to `R2_BUCKET_NAME` and `bk/<ts>/skills/` |
| 41 | test_invalid_backup_json_is_non_retryable | test_sync_testlog_to_r2.py | activity | Malformed `R2_ADDITIONAL` | `r2_additional_not_json`, non-retryable |
| 42 | test_unsupported_origin_is_non_retryable | test_sync_testlog_to_r2.py | activity | origin != ais skill | `r2_backup_origin_unsupported:<o>`, non-retryable |
| 43 | test_invalid_skill_list_is_non_retryable | test_sync_testlog_to_r2.py | activity | `list` not a string list | `r2_backup_skill_list_invalid`, non-retryable |
| 44 | test_unknown_skill_is_recorded_as_failed | test_sync_testlog_to_r2.py | activity | Skill not found | Recorded as `<name>:not_found` in `skills_failed`, other skills still backed up |
| 45 | test_skill_fetch_failure_is_recorded_not_raised | test_sync_testlog_to_r2.py | activity | Skills API error | Recorded in `skills_failed`, run succeeds (best-effort) |
| 46 | test_sync_result_includes_skills_backup | test_sync_testlog_to_r2.py | workflow | Sync workflow with backup config | Result carries `skills_backed_up`/`skills_failed`; workbook and skill objects both in R2 under the same `bk/<ts>/` prefix |
| 47 | test_skill_without_definition_is_recorded_not_crashing | test_sync_testlog_to_r2.py | activity | Skill returned without `definition` | Recorded as `<name>:no_definition` in `skills_failed`, no `AttributeError`, nothing uploaded |
| 48 | test_backup_prefix_matches_bk_timestamp_format | test_sync_testlog_to_r2.py | activity | r2-backup-prefix clock read | Prefix matches `bk/` + 14 digits (YYYYMMDDHHMISS) |
| 49 | test_prune_deletes_over_one_year_and_keeps_monthly_snapshots | test_sync_testlog_to_r2.py | activity | r2-prune-backups retention | >1 year folders deleted; 1 week–1 year reduced to newest per calendar month; ≤1 week all kept; non-timestamp segments and the current run folder untouched |
| 50 | test_prune_keeps_newest_folder_of_each_previous_month_within_one_year | test_sync_testlog_to_r2.py | activity | Monthly snapshot selection | Of several folders in one month only the newest survives |
| 51 | test_prune_list_failure_is_reported_not_raised | test_sync_testlog_to_r2.py | activity | Prune list error | Recorded in `errors` as `list:<detail>`, nothing deleted, run not failed |
| 52 | test_prune_delete_failure_is_reported_not_raised | test_sync_testlog_to_r2.py | activity | Prune delete error | Recorded in `errors` as `delete:<ts>:<detail>`, folder not counted as deleted |
| 53 | test_prune_missing_config_is_non_retryable | test_sync_testlog_to_r2.py | activity | Missing R2 env vars on prune | `r2_not_configured`, non-retryable |
| 54 | test_sync_prunes_old_backups_before_uploading | test_sync_testlog_to_r2.py | workflow | Sync workflow with old backups present | Ancient `bk/<ts>/` folder pruned before the upload; current run folder kept; `pruned_folders`/`pruned_objects` in the result |
| 55 | test_legacy_destfolder_used_when_no_destsubfolder | test_sync_testlog_to_r2.py | activity | Legacy `R2_ADDITIONAL` format | `destfolder` alone still maps to `bk/<ts>/<destfolder>/<name>.md` |

Rows 16-18 are one test function parametrized over three signal pairs.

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
| `R2_BUCKET_NAME` | `r2_bucket_name_docs` |
| `R2_ADDITIONAL` | `r2_additional` |

**Scheduled job**

| Setting | Value |
|---|---|
| Workflow | `purge-testlog-files` |
| Deployment | `update-github-log-worker` |
| Schedule spec | every 10 minutes |
| Status | Scheduled |

**How to deploy**

1. Create the workspace secrets (`githubtoken`, `fileapikey`, `githubblogowner`, `githublogrepo`, plus `r2_access_key_id`, `r2_secret_access_key`, `r2_endpoint_url`, `r2_bucket_name_docs`, `r2_additional` for the R2 copy and skill backup) in the Mistral workspace. Values live only in the workspace secrets — never in this repo, the code, or a conversation. `R2_ADDITIONAL` holds no credentials, just the backup config JSON.
2. In Mistral Studio, open Build → Workflows → Deployments and create (or edit) the `update-github-log-worker` deployment with the repository, branch, build directory, Dockerfile path and replica count from the table above.
3. Bind the secrets as environment variables using the mapping table (`GITHUB_TOKEN=githubtoken`, and so on).
4. Create the scheduled job: workflow `purge-testlog-files` on this deployment, schedule spec every 10 minutes. The worker registers no schedules itself (`worker/entrypoints/worker.py` delegates that to the deployment init step), so without this schedule the Files API uploads are never purged and published workbooks live until manual deletion.
5. Deploy the branch. `purge-testlog-files` deletes the worker's own Files API uploads older than 30 min (`PURGE_MAX_AGE` in `update_github_log.py`), so a `signed_url` effectively dies within ~40 min (30 min retention + up to one 10-min tick).

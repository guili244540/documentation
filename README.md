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
- `sync-testlog-to-r2` — standalone backup of configured repo files and workspace skills to Cloudflare R2, independent of `update-github-log` (start it on demand, or on a schedule). Everything is driven by the `R2_ADDITIONAL` env var (required — it is the only source of backup destinations), e.g. 
````
{
  "envvar": {
    "origin": "mistral workflows",
    "list": [
      "GITHUB_LOG_OWNER",
      "GITHUB_LOG_REPO",
      "R2_ENDPOINT_URL",
      "R2_ADDITIONAL"
    ],
    "destbucket": "docs",
    "destfolder": "bk",
    "destsubfolder": "env"
  },
  "envvarnodisplay": {
    "origin": "mistral workflows",
    "list": [
      "GITHUB_TOKEN",
      "R2_ACCESS_KEY_ID",
      "FILES_API_KEY",
      "R2_SECRET_ACCESS_KEY"
    ],
    "destbucket": "docs",
    "destfolder": "bk",
    "destsubfolder": "env"
  },
  "file": {
    "origin": "gitrepo",
    "list": [
      "Response Repository Matrix.xlsx",
      "README.md"
    ],
    "destbucket": "docs",
    "destfolder": "bk",
    "destsubfolder": "files"
  },
  "skill": {
    "origin": "aiskill",
    "list": [
      "update-github-log",
      "update-github-log",
      "sync-testlog-to-r2",
      "directorate-a-advisory-agent-d3a"
    ],
    "destbucket": "docs",
    "destfolder": "bk",
    "destsubfolder": "skill"
  },
  "cfudatabase": {
    "origin": "storage_bucket",
    "destbucket": "cfu",
    "origfolder": "original",
    "destfolder": "anonymized"
  }
}
````
Each section is optional but at least one is required, and sections are independent: `destbucket` is required per section, `destfolder` defaults to `bk`, and `destsubfolder` to none for files, `skills` for skills and `env` for env vars. Duplicate list entries are backed up once (first occurrence wins); unknown sections (e.g. `cfudatabase`) are ignored. Every run writes under `<destfolder>/<ts>/`, where `<ts>` is the 14-digit UTC timestamp `YYYYMMDDHHMISS` minted once per run by `r2-backup-timestamp`. Run shape: `r2-backup-timestamp` → `r2-prune-backups` (best-effort retention per `(destfolder, destbucket)` target: folders older than 1 year deleted, folders 1 week–1 year reduced to the newest per calendar month, newer folders all kept; reported via `pruned_folders`/`pruned_objects`/`prune_errors`) → `r2-backup-files`, `r2-backup-envvars` and `r2-backup-skills`, writing under `<destfolder>/<ts>/<destsubfolder>/` in the section's bucket: repo files from `file.list`, each `envvar`/`envvarnodisplay` variable as one `text/plain` object (full value for `envvar`, last 3 characters for `envvarnodisplay`; missing → `Not found`, empty → `empty`, full markers also for secrets; JSON values pretty-printed), and each `skill.list` skill as SKILL.md (restorable via `write_skill`) plus its assets. Item failures are best-effort, reported per item in `files_failed`/`envvars_failed`/`skills_failed` as `<path>:<reason>`/`<name>:<reason>`; configuration errors and GitHub 401/403 are non-retryable. The output carries `backup_ts`, the `*_backed_up`/`*_failed` lists and the prune fields; variable contents and credentials never appear in it. R2 credentials are bound at deploy time as `R2_*` env vars and read only inside the activities; skills are fetched with the Files API key (`FILES_API_KEY`).

**Design rules.**

- Workflow code stays deterministic.
- Repo, path, branch, sheet and header row are worker configuration.
- Columns are matched by header name and categorical fields are validated against the `Lists` sheet, so extra or reordered columns do not break the append.

**Layout and tests.** Workflow definitions and activities live in `workflow/apps/worker/src/worker/workflows/`; tests run against a mocked GitHub API in `workflow/apps/worker/tests/` (`cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker`). The worker image is built from `workflow/deploy/docker/Dockerfile.worker`; app wiring is in `workflow/mistral.json`.

### Worker test suite

82 tests, all passing (`82 passed`). "Workflow" tests run the full workflow in Temporal's time-skipping test environment; "activity" tests call the activity directly against a fake Files API; "entrypoint" tests exercise the worker process's signal handling. The full per-test table lives in [`workflow/apps/worker/tests/README.md`](workflow/apps/worker/tests/README.md).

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

`GITHUB_TOKEN`, `FILES_API_KEY`, `R2_ACCESS_KEY_ID` and `R2_SECRET_ACCESS_KEY` hold credentials (secrets); `GITHUB_LOG_OWNER`, `GITHUB_LOG_REPO`, `R2_ENDPOINT_URL` and `R2_ADDITIONAL` are plain configuration. The four secrets are backed up by `sync-testlog-to-r2` only in truncated form (last 3 characters, via the `envvarnodisplay` section of `R2_ADDITIONAL`).

**Scheduled jobs**

| Setting | Value |
|---|---|
| Workflow | `purge-testlog-files` |
| Deployment | `update-github-log-worker` |
| Schedule spec | every 10 minutes |
| Status | Scheduled |

| Setting | Value |
|---|---|
| Workflow | `sync-testlog-to-r2` |
| Deployment | `update-github-log-worker` |
| Schedule spec | every Mon–Fri at 13:00 and 21:00 |
| Status | Scheduled |

**How to deploy**

1. Create the workspace secrets (`githubtoken`, `fileapikey`, `githubblogowner`, `githublogrepo`, plus `r2_access_key_id`, `r2_secret_access_key`, `r2_endpoint_url`, `r2_additional` for the R2 backup) in the Mistral workspace. Values live only in the workspace secrets — never in this repo, the code, or a conversation. `R2_ADDITIONAL` holds no credentials, just the backup config JSON (required: it is the only source of backup destinations — buckets come from its per-section `destbucket`).
2. In Mistral Studio, open Build → Workflows → Deployments and create (or edit) the `update-github-log-worker` deployment with the repository, branch, build directory, Dockerfile path and replica count from the table above.
3. Bind the secrets as environment variables using the mapping table (`GITHUB_TOKEN=githubtoken`, and so on).
4. Create the scheduled jobs: workflow `purge-testlog-files` on this deployment, schedule spec every 10 minutes, and workflow `sync-testlog-to-r2`, every Mon–Fri at 13:00 and 21:00. The worker registers no schedules itself (`worker/entrypoints/worker.py` delegates that to the deployment init step), so without the first schedule the Files API uploads are never purged and published workbooks live until manual deletion.
5. Deploy the branch. `purge-testlog-files` deletes the worker's own Files API uploads older than 30 min (`PURGE_MAX_AGE` in `update_github_log.py`), so a `signed_url` effectively dies within ~40 min (30 min retention + up to one 10-min tick).

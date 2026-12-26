# Chat recorder
- Track and evaluate Mistral Vibe Chat questions and answers for reuse
- Backup the evaluation file, the skills and the environment variables

## Contents

- `Response Repository Matrix.xlsx` — the QA records: one row per tested question/answer, with quality rating, error category, correction level and the final human-edited answer.
- `workflow/` — the Mistral Workflows app (`update-github-log`) that maintains the matrix from a chat.

## The workflow app (`workflow/`)

### Goal
1. Let a chat agent record each new prompt/answer test in `Response Repository Matrix.xlsx` in this repository — and hand out the current workbook as a download — without anyone needing GitHub access of their own.
2. Create scheduled backup of relevant data and content.  

### Architecture
A single Python worker (`workflow/apps/worker`) built on Mistral Workflows serves all workflows from one process. Chat-facing workflows (`update-github-log`, `download-testlog`) read and write the Excel workbook via the GitHub API and distribute it through the Mistral Files API (signed URLs, auto-purged after 30 min). Background workflows (`purge-testlog-files`, `sync-testlog-to-r2`) run on schedules: one cleans up expired Files API uploads, the other backs up repo files, env vars, and skills to Cloudflare R2. The worker is packaged as a Docker image and deployed on Mistral AI Studio. All credentials are injected as env vars at deploy time; secrets contents never appear in the output.

**How it works.**

- `update-github-log` — appends a new row to the `Test Log` sheet, or updates an existing `Test ID` row in place (`update_existing`); `dry_run` plans the change without committing. Run shape: `read_qa_records` (GET the workbook) → dry-run gate → `commit_qa_records` (edit with openpyxl, PUT using the blob sha as an optimistic lock) → `verify_qa_records` (GET the file back and confirm the row landed).
- `download-testlog` — read-only sibling that returns the file name, blob sha, size and the existing/next Test IDs plus the Files API `file_id` and `signed_url`, through the same `read_qa_records` activity, so the chat can offer the workbook as a download via the signed URL.
- `purge-testlog-files` — retention cron (runs every 10 min): deletes the worker's own Files API uploads older than 30 min, so a published workbook lives at most ~40 min. The registry of uploaded ids is process-local: after a worker restart it is empty, so uploads from before the restart are orphaned — the purge only ever deletes ids in its own registry, never other files, so those orphans live until manual deletion.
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
 - Sections are optional but at least one is required; `destbucket` is required per section, `destfolder` defaults to `bk`, `destsubfolder` varies by type.
 - Each run mints a UTC timestamp and backs up files, env vars, and skills into `<destfolder>/<ts>/<destsubfolder>/` in the section's bucket.

**Design rules.**

- Workflow code stays deterministic.
- Repo, path, branch, sheet and header row are worker configuration.
- Columns are matched by header name and categorical fields are validated against the `Lists` sheet, so extra or reordered columns do not break the append.

**Layout and tests.** Workflow definitions and activities live in `workflow/apps/worker/src/worker/workflows/`; tests run against a mocked GitHub API in `workflow/apps/worker/tests/` (`cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker`). The worker image is built from `workflow/deploy/docker/Dockerfile.worker`; app wiring is in `workflow/mistral.json`.

### Worker test suite

82 tests, all passing (`82 passed`). "Workflow" tests run the full workflow in Temporal's time-skipping test environment; "activity" tests call the activity directly against a fake Files API; "entrypoint" tests exercise the worker process's signal handling. The full per-test table lives in [`workflow/apps/worker/tests/README.md`](workflow/apps/worker/tests/README.md).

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

1. Create the workspace secrets (`githubtoken`, `fileapikey`, `githubblogowner`, `githublogrepo`, plus `r2_access_key_id`, `r2_secret_access_key`, `r2_endpoint_url`, `r2_additional` for the R2 backup) in the Mistral workspace. Values live only in the workspace secrets — never in this repo, the code, or a conversation.
2. In Mistral Studio, open Build → Workflows → Deployments and create (or edit) the `update-github-log-worker` deployment with the repository, branch, build directory, Dockerfile path and replica count from the table above.
3. Bind the secrets as environment variables using the mapping table (`GITHUB_TOKEN=githubtoken`, and so on).
4. Create the scheduled jobs from the tables above. The worker registers no schedules itself (`worker/entrypoints/worker.py` delegates that to the deployment init step), so without the `purge-testlog-files` schedule the Files API uploads are never purged and published workbooks live until manual deletion.
5. Deploy the branch.

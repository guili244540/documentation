# SPEC — Standalone `sync-testlog-to-r2` workflow: copy the matrix workbook from GitHub to Cloudflare R2

- **Status:** done, 2026-12-12
- **Branch:** `filesR2`
- **Scope:** `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py` (new),
  `workflow/apps/worker/tests/test_sync_testlog_to_r2.py` (new),
  `workflow/apps/worker/pyproject.toml`, `workflow/.env.example`, `README.md`

## 1. Problem

The `update-github-log-worker` deployment already carries the Cloudflare R2 connection
settings as environment variables bound to workspace secrets (`R2_ACCESS_KEY_ID`,
`R2_SECRET_ACCESS_KEY`, `R2_ENDPOINT_URL`, `R2_BUCKET_NAME`), but nothing uses them yet.
The owner wants to copy the last version of `Response Repository Matrix.xlsx` from the
GitHub repository to the R2 `docs` bucket **independently** of `UpdateGitHubLog.run()` —
i.e. as its own workflow that can be started on demand (or scheduled), not as a step inside
the log-update run.

## 2. Requirements

- A new workflow `sync-testlog-to-r2` served by the same worker, next to `update-github-log`,
  `download-testlog` and `purge-testlog-files`.
- Run shape: `read_testlog` (the existing activity that GETs the workbook from GitHub and
  returns base64 bytes + blob sha + file name) → new activity `r2-upload-testlog` that
  uploads those bytes to R2.
- The upload **overwrites a fixed object key** (default: the file name, e.g.
  `Response Repository Matrix.xlsx`; overridable via `R2_OBJECT_KEY`), so the bucket always
  holds the last version. Content type is the xlsx media type.
- Output: `file_name`, `blob_sha`, `size_bytes`, `r2_bucket`, `r2_key` — enough to confirm
  which GitHub blob was copied where. No workbook bytes in the output.
- R2 credentials are read from the environment **inside the activity only** (deterministic
  workflow rule), and never appear in results or logs; failures log error class/code only.
- Missing R2 configuration fails the run with `r2_not_configured` (non-retryable). R2/API
  failures raise retryable `WorkflowError`s so the activity retry policy applies; permanent
  client errors (4xx) are non-retryable.

## 3. Constraints

- Workflow code stays deterministic: no env reads in the workflow body; configuration is
  worker env, read in activities (same rule as `_github_config()`).
- Reuse `read_testlog` unchanged (it also publishes to the Mistral Files API as today —
  harmless side effect, same as `download-testlog`).
- boto3 is the S3-compatible client, imported lazily inside the client seam so tests never
  need it installed; R2 specifics: `region_name="auto"`, SigV4, path-style addressing.
- No `GITHUB_API_RATE_LIMIT` on the R2 activity (GitHub-specific); the read keeps it.
- `boto3` added to `workflow/apps/worker/pyproject.toml` (resolved by uv at image build
  time; no committed lockfile).
- README (per the AGENTS.md README-sync rule) and `workflow/.env.example` updated.

## 4. Acceptance criteria

- Full worker suite passes (`cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker`),
  including new tests: activity happy path (bucket/key/content-type/bytes, no credential
  leakage), custom `R2_OBJECT_KEY`, missing-config error, 4xx non-retryable vs 5xx/network
  retryable errors, and workflow-level run against the mocked GitHub API asserting the R2
  upload received the served workbook bytes and no PUT happened.
- `boto3` resolves and imports in the worker environment.
- README lists four workflows, the new tests, and the R2 env-var→secret mapping.

## 5. Decisions

- Standalone workflow (not a step in `update-github-log`): the run's only purpose is the
  transfer, so an R2 failure fails the workflow (after retries) instead of being a
  best-effort flag.
- Fixed key with overwrite = "last version" semantics; history/timestamped keys left for
  the future if needed.
- `download-testlog.py` is the structural template (small workflow reusing `read_testlog`).

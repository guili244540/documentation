# SPEC — Drop base64_content from download-testlog; document the Studio deployment

- **Status:** done, 2026-12-12
- **Branch:** `filesCheck` (PR #4)
- **Scope:** `workflow/apps/worker/src/worker/workflows/download_testlog.py`,
  `workflow/apps/worker/tests/test_download_testlog.py`, `README.md`

## 1. Problem

`download-testlog` returned the whole workbook inline as `base64_content`, which dominated
the workflow result (base64 is ~33% larger than the raw .xlsx) and duplicated the download
path that already exists through the Mistral Files API (`file_id` + short-lived
`signed_url`). The signed-URL path was verified working, so the inline copy was redundant.

## 2. Requirements

- `DownloadTestLogOutput` no longer carries `base64_content`; the workbook bytes are
  retrievable only via the Files API (`signed_url` in chat, or `/v1/files/{file_id}/content`
  with a workspace token).
- All other output fields stay unchanged: `file_name`, `blob_sha`, `size_bytes`,
  `next_test_id`, `existing_test_ids`, `file_id`, `signed_url`.
- When the Files API upload fails, `file_id`/`signed_url` are empty and there is **no**
  inline fallback anymore.
- The workflow docstring, the worker tests and `README.md` (per the AGENTS.md README-sync
  rule) must reflect the change.
- Separately: store the Mistral Studio deployment settings for `update-github-log-worker`
  (repo, branch, build directory, Dockerfile path, replicas, env-var→secret mapping) and
  the `purge-testlog-files` schedule (every 10 minutes) in the README, with a step-by-step
  deploy explanation. Only secret *names*, never values.

## 3. Constraints

- `read_testlog` (shared with `update-github-log`) still returns `base64_content` internally;
  only the `download-testlog` *output* drops it. `update-github-log` output is untouched.
- `size_bytes` is still computed from the decoded bytes inside the workflow.
- Deterministic workflow code; no environment reads in the workflow body.
- README purge-cadence references must match the deployed schedule (every 10 min), so a
  published workbook lives at most ~40 min (30 min `PURGE_MAX_AGE` + one 10-min tick).

## 4. Acceptance criteria

- `pytest tests/test_download_testlog.py` passes with assertions that `base64_content` is
  absent from the result.
- Full worker suite passes (excluding the two entrypoint modules that cannot even be
  collected in a plain sandbox: missing `mistralai_capabilities`).
- README documents the Files API as the single download approach and contains the Studio
  deployment settings + purge schedule section.

## 5. Decisions

- Keep `size_bytes`, `blob_sha`, `next_test_id`, `existing_test_ids` in the output: they are
  small and useful for sanity checks even without the bytes.
- No fallback when the upload fails: an empty `signed_url` is reported to the caller,
  who can re-run the workflow (a fresh execution re-uploads).

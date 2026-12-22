# SPEC — config-driven roots, multi-file backup, per-section buckets for sync-testlog-to-r2

- **Status:** proposed, 2026-12-22 (awaiting owner approval of section 3 decisions)
- **Branch:** `codeClean`
- **Scope:** `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`,
  `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`, `README.md`.
  **Untouched per owner instruction:** `update_github_log.py`, `download_testlog.py`
  (reused via import only).

## 1. Problem

The owner's `R2_ADDITIONAL` now has two sections and redefines `destfolder`:

```json
{
  "file":  {"origin": "gitrepo", "list": ["Response Repository Matrix.xlsx", "README.md"],
            "destbucket": "docs", "destfolder": "bk", "destsubfolder": "files"},
  "skill": {"origin": "aiskill", "list": ["update-github-log", "..."],
            "destbucket": "docs", "destfolder": "bk", "destsubfolder": "skill"}
}
```

Today `sync-testlog-to-r2`: hardcodes the `bk/` root, backs up only the single
workbook through `read_testlog` + `r2-upload-testlog` (workbook name hardcoded via
`GITHUB_LOG_PATH`), and takes the bucket from `R2_BUCKET_NAME` (fallback for
`destbucket`). The owner wants: root from `destfolder`, every file in `file.list`
backed up, bucket from each section's `destbucket`, and `R2_BUCKET_NAME` references
removed entirely (the env var will be deleted from the deployment).

## 2. Requirements

- **R1 — configurable root.** The backup root comes from each section's `destfolder`
  (default `bk` when absent). Keys become `<destfolder>/<ts>/<destsubfolder>/<name>`.
  The previous change's legacy rule ("`destfolder` alone acts as subfolder") is
  **removed**: `destfolder` now always means the root.
- **R2 — multi-file backup.** A new `r2-backup-files` activity backs up every entry
  of `file.list` (repo-relative paths, used verbatim in the GET URL and the R2 key)
  from GitHub to `<file.destfolder>/<ts>/<file.destsubfolder>/<path>` in
  `file.destbucket`. No hardcoded workbook name anywhere in `sync_testlog_to_r2.py`.
  `read_testlog` is no longer used by this workflow (side effects dropped: no Files
  API publish, no sheet validation — those stay in `update-github-log` /
  `download-testlog`, untouched).
- **R3 — per-section buckets.** `destbucket` is required per section; file and skill
  backups are independent (different buckets/roots allowed). All `R2_BUCKET_NAME`
  reads removed from `_r2_config` and fallbacks.
- **R4 — `R2_ADDITIONAL` becomes required.** It is now the only source of
  destinations: unset/empty, or with neither `file` nor `skill` section →
  non-retryable `r2_not_configured`. Each section is optional (absent = skip that
  backup kind). Section config errors stay non-retryable: unsupported origin
  (`gitrepo` for file, `aiskill` for skill), invalid list, missing `destbucket`.
- **R5 — one timestamp per run.** `r2-backup-prefix` becomes `r2-backup-timestamp`,
  minting the bare 14-digit UTC `ts` (activity, determinism preserved). Every
  activity builds its own keys from its section config + `ts`.
- **R6 — pruning follows the roots.** `r2-prune-backups` prunes every distinct
  `destfolder` root found in the config (never guesses), same retention policy,
  `now_ts` = run `ts`; error strings become root-qualified.
- **R7 — output redesigned for multi-file/multi-bucket** (section 3, Q3).
- **R8 — tests + README updated**; SPEC/PLAN archived as `20261222b`.

## 3. Decisions (owner-approved 2026-12-22)

- **Q1 — file failure semantics: B, best-effort per file (owner choice).** Per-file
  GET/PUT failures are recorded in `files_failed` as `<path>:<reason>` and the run
  completes (skills-style). Accepted tradeoff: transient per-file errors do not get
  automatic activity retries. Reasons: `not_found` (GitHub 404), `github_http_<status>`
  (other GET statuses), `github_api_unavailable` (network), `unexpected_response`
  (bad payload), `r2_upload_failed:<detail>` (R2 PUT). Auth/scope errors (401/403)
  still raise non-retryable — they affect every file, not just one. Config errors
  remain non-retryable as in R4.
- **Q2 — `R2_OBJECT_KEY` escape hatch: removed (approved).** Superseded by
  `destfolder`/`destsubfolder`/`list`; all reads removed.
- **Q3 — output contract: replaced (approved).** Single-file fields (`file_name`,
  `blob_sha`, `size_bytes`, `r2_bucket`, `r2_key`, `r2_backup_prefix`) replaced by
  `backup_ts: str` + `files_backed_up: list[{path, bucket, key, blob_sha,
  size_bytes}]` + `files_failed: list[str]`; `skills_backed_up`/`skills_failed`/
  `pruned_*` unchanged. Consequence: the Studio skill `sync-testlog-to-r2` doc
  (reports the old fields) must be updated afterwards — offered as a follow-up.
- **D4 — content types.** Small static map: `.xlsx` → the existing
  `XLSX_MEDIA_TYPE` (imported), `.md` → `text/markdown`, everything else →
  `application/octet-stream`. No `mimetypes` (platform-dependent).
- **D5 — GitHub access reused, not modified.** `r2-backup-files` imports
  `_github_config`, `_github_async_client` (test seam), `_auth_headers`,
  `_require_ok` and `GITHUB_API_RATE_LIMIT` from `update_github_log` (module import,
  so existing monkeypatch seams keep working). Owner/repo/branch/token come from
  the existing `GITHUB_LOG_*`/`GITHUB_TOKEN` env; only the path comes from
  `file.list`.

## 4. Acceptance criteria

- `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker -q` passes
  with reworked tests: multi-file backup (2 files → 2 keys under
  `bk/<ts>/files/`), per-section buckets (file and skill in different buckets),
  configurable root (non-`bk` `destfolder`), `R2_BUCKET_NAME`/`R2_OBJECT_KEY` no
  longer read, missing `destbucket`/`R2_ADDITIONAL` non-retryable, default root
  `bk` and default skill subfolder `skills`, per-file failures recorded in
  `files_failed` while the run completes, GitHub auth errors still non-retryable,
  pruning across distinct roots, timestamp format.
- Semgrep clean on `sync_testlog_to_r2.py` (same pre-existing `update_github_log.py`
  finding as before, untouched file).
- `README.md` documents the new `R2_ADDITIONAL` shape, key layout, output fields
  and test table.

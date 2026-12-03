# SPEC — Remove the blob-sha upload cache and the superseded-upload deletion

- **Status:** in progress, 2026-12-03
- **Branch:** `filesCheck`
- **Scope:** `workflow/apps/worker/src/worker/workflows/update_github_log.py` and its tests.

## 1. Problem

`publish-testlog-file` kept a process-local blob-sha cache (`_file_id_cache`) and deleted the
previous upload when a new one landed (`_last_published_file_id`). Consequence: downloading an
unchanged workbook returned the *cached* `file_id` with a re-minted signed URL, but the file was
still purged at its original upload + 30–35 min mark — a fresh download could hand out a link
that died within minutes.

## 2. Decision

Remove both mechanisms entirely — no opt-in parameter, no fallback mode:

- Every `publish-testlog-file` call uploads a fresh copy, so each returned
  `file_id`/`signed_url` gets the full 30–35 min retention window.
- No eager deletion of previous uploads: the `purge-testlog-files` cron (age > `PURGE_MAX_AGE`,
  running every 5 min) is the **only** cleanup. Several copies/versions of the workbook may
  coexist in the Files API for up to ~35 min each — accepted: each has its own id, and the volume
  (~90 uploads/day worst case, ~30 KB each) is negligible for the Files API.

## 3. Requirements / acceptance criteria

- **R1.** `_file_id_cache`, `_last_published_file_id`, `_forget_published_file` and the supersede
  `delete_async` call are gone. `PublishTestLogFileInput` loses `blob_sha` (it only existed to key
  the cache); both call sites (`read_testlog`, `verify_testlog`) are updated.
- **R2.** `publish_testlog_file` reduces to: upload → register in `_published_registry` → mint
  signed URL → return. Upload failure still resolves to an empty `PublishedFile` (inline artifact
  path keeps working); a signed-URL failure only empties `signed_url`; credentials never appear in
  results or logs.
- **R3.** The purge still deletes only ids in the process-local registry older than `PURGE_MAX_AGE`
  (never via `files.list`). The process-local-registry caveat (a restart orphans pre-restart
  uploads until manual deletion) stays documented in `README.md`.
- **R4.** Tests: all cache/supersede assertions removed; new tests assert that every call uploads a
  fresh copy and that nothing is deleted eagerly. `cd workflow && bash tools/uv.sh run --all-packages
  pytest apps/worker` passes.
- **R5.** `README.md` stays in sync with the code (it never mentioned the cache; re-check after the
  change).

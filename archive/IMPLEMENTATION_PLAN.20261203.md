# IMPLEMENTATION PLAN — Remove the blob-sha upload cache and the superseded-upload deletion

## 1. `workflow/apps/worker/src/worker/workflows/update_github_log.py`

- Drop `blob_sha` from `PublishTestLogFileInput`; update the two call sites in `read_testlog` and
  `verify_testlog`.
- Drop the globals `_file_id_cache` and `_last_published_file_id`, and the helper
  `_forget_published_file`; keep `_published_registry` (file_id -> upload time).
- `publish_testlog_file`: remove the whole cache-hit branch (including the `files.retrieve_async`
  existence check / 404 eviction) and the supersede-deletion block. The body becomes
  upload → `_published_registry[file_id] = _now()` → `_refresh_signed_url` → return.
  Rewrite the activity docstring accordingly.
- `purge_old_testlog_files`: replace `_forget_published_file(file_id)` with
  `_published_registry.pop(file_id, None)`; update the docstring (no more cache reconciliation).

## 2. Tests (`workflow/apps/worker/tests/`)

- `test_update_github_log.py`: `install_fake_files` no longer resets the removed globals;
  `FakeFilesAPI` loses `retrieve_async` / `fail_retrieve` / `retrieved` (nothing calls retrieve
  anymore); `test_committed_output_carries_file_id` now expects `files.deleted == []` and both
  uploads (`file-1`, `file-2`) registered for the purge.
- `test_publish_testlog_file.py`: `make_input` drops `blob_sha`; replace the cache-hit and
  supersede tests with one test asserting every call uploads a fresh copy (distinct ids, no
  deletes, both registered, signed URL minted per call); failure tests drop cache assertions.
- `test_purge_testlog_files.py`: `make_input` drops `blob_sha`; drop `_file_id_cache` assertions;
  the purge-then-republish test asserts the next publish uploads a fresh `file-2`.

## 3. Verification

- `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker`.
- Grep `README.md` for cache/supersede mentions (none expected) to honour the README-sync rule.

## 4. Wrap-up

- Move `SPEC.md` → `archive/SPEC.20261203.md` and `IMPLEMENTATION_PLAN.md` →
  `archive/IMPLEMENTATION_PLAN.20261203.md` (AGENTS.md).
- Leave the working tree dirty: local session, the owner handles git operations.

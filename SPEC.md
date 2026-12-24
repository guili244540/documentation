# SPEC — fix `r2-prune-backups` `ParamValidationError` on first page

- **Status:** proposed 2026-12-24, awaiting owner approval
- **Branch:** `codeClean`
- **Scope:** `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`,
  `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`

## 1. Problem

Every run of the `r2-prune-backups` activity fails its listing step with
`list:<root>:ParamValidationError` (observed: `list:bk:ParamValidationError`,
Studio run 2026-12-23 20:00 UTC, `deleted_folders: []`, `deleted_objects: 0`).
Root cause: `r2_prune_backups` calls `client.list_objects_v2(..., ContinuationToken=token)`
with `token = None` on the first page. Botocore validates the type of every
parameter passed explicitly, and `None` is not a valid `str` for
`ContinuationToken` — the key must be omitted until a token exists. The error
is raised client-side, before any request reaches R2.

## 2. Requirements

- **R1 — conditional pagination token.** In `r2_prune_backups`, pass
  `ContinuationToken` only when it is not `None`; the first `list_objects_v2`
  call sends only `Bucket` and `Prefix`.
- **R2 — no behavior change otherwise.** Retention policy, batched
  `delete_objects` (1000 per call), root-qualified `errors` entries, and the
  best-effort (never raise on list/delete) semantics stay exactly as they are.
- **R3 — regression test.** A test that runs `r2_prune_backups` against a fake
  client which rejects an explicitly-passed `ContinuationToken=None` the way
  botocore does, asserting the prune succeeds and deletes the expected folders.
- **R4 — fake hardening.** The in-memory S3 fake in the test module mirrors
  botocore: an explicitly passed `ContinuationToken=None` is rejected (or the
  parameter is keyword-only without a `None` default and the code under test
  must not pass it), so this class of bug is caught by tests, not in production.
- **R5 — tests + README.** Existing prune tests keep passing unchanged; README
  needs no change (no user-visible behavior change beyond the bug fix).

## 3. Decisions

- **D1 — fix location:** build the kwargs dict and add `ContinuationToken` only
  when set (`if token is not None`), instead of sentinel values or try/except
  around the first call.
- **D2 — fake strictness:** rather than making the fake raise, give its
  `list_objects_v2` a signature that cannot accept `None` silently (e.g. read
  the token from `**kwargs` and fail if present with value `None`), so both the
  fixed code and any future regression are exercised realistically.

## 4. Acceptance criteria

- `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker -q`
  passes, including a new regression test where the fake rejects
  `ContinuationToken=None` and `r2_prune_backups` still lists, paginates and
  prunes correctly (multi-page listing included).
- The new regression test fails on the current code (passing
  `ContinuationToken=None`) and passes after the fix.
- Manual reproduction shape: with the old code, first-page listing raises
  `ParamValidationError`; with the fix, `errors` is empty and folders older than
  the retention policy are deleted.

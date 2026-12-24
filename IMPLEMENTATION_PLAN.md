# IMPLEMENTATION PLAN — fix `r2-prune-backups` `ParamValidationError`

Reference: `SPEC.md` (proposed 2026-12-24). Branch: `codeClean`.

## 1. `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`

- In `r2_prune_backups` (listing loop, ~line 397): build `kwargs = {"Bucket":
  bucket, "Prefix": prefix}`, add `kwargs["ContinuationToken"] = token` only
  when `token is not None`, and call `client.list_objects_v2(**kwargs)`.
  No other logic changes.

## 2. `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`

- Harden the in-memory fake's `list_objects_v2` so an explicitly passed
  `ContinuationToken=None` is rejected like botocore does (e.g. pull the token
  from `**kwargs` and raise `TypeError`/`ParamValidationError`-style error on
  `None`).
- Add a regression test: multi-page listing under `bk/` with folders spanning
  the retention boundaries; assert `errors == []`, expected folders deleted,
  and that the fake saw no `None` token. Verify the test fails on the old code.

## 3. Verification (from `workflow/`)

- `bash tools/uv.sh run --all-packages pytest apps/worker -q`
- semgrep via the `worker:semgrep` target command.

## 4. `README.md`

- No change needed (internal bug fix, no user-visible contract change); confirm
  the sync section still matches the code.

## 5. Archive (when implementation is done)

- Move `SPEC.md` → `archive/SPEC.20261224.md` and `IMPLEMENTATION_PLAN.md` →
  `archive/IMPLEMENTATION_PLAN.20261224.md`.

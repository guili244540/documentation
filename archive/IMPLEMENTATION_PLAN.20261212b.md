# IMPLEMENTATION PLAN — Standalone `sync-testlog-to-r2` workflow

1. `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py` (new)
   - `_r2_config()`: read `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_ENDPOINT_URL`,
     `R2_BUCKET_NAME` from env; missing any → `WorkflowError("r2_not_configured:...", non_retryable=True)`.
   - `_r2_client(cfg)`: lazy `import boto3`; `boto3.client("s3", endpoint_url=..., region_name="auto",
     config=Config(signature_version="s3v4", s3={"addressing_style": "path"}))`. Monkeypatch seam for tests.
   - `@workflows.activity(name="r2-upload-testlog")` `r2_upload_testlog(R2UploadInput)`:
     decode base64, `put_object(Bucket, Key=R2_OBJECT_KEY or file_name, Body, ContentType=XLSX_MEDIA_TYPE)`;
     return `R2UploadResult(synced, bucket, key)`. Errors: botocore `ClientError` →
     `WorkflowError(f"r2_upload_failed:{code}")`, non-retryable for 4xx codes, retryable otherwise.
   - `@workflows.workflow.define(name="sync-testlog-to-r2")` `SyncTestLogToR2.run()`:
     `read_testlog` → decode for `size_bytes` → `r2_upload_testlog` → `SyncTestLogToR2Output`
     (`file_name`, `blob_sha`, `size_bytes`, `r2_bucket`, `r2_key`).
2. `workflow/apps/worker/pyproject.toml` — add `"boto3>=1.35.0"` to dependencies.
3. `workflow/apps/worker/tests/test_sync_testlog_to_r2.py` (new)
   - `FakeR2` (records `put_object` calls, optional `ClientError` failure) + `install_fake_r2`
     (monkeypatch `_r2_client`, set R2 env vars); reuse `FakeGitHub`/`install_fake_github`,
     `FakeFilesAPI`/`install_fake_files`, `make_workbook_b64` from `test_update_github_log`.
   - Activity tests: happy path (bucket/key/body/content type, credentials absent from result),
     custom `R2_OBJECT_KEY`, missing env → `r2_not_configured`, 403 → non-retryable,
     503/network → retryable.
   - Workflow tests (Temporal test env, `create_test_worker`): full run uploads the served
     workbook to R2, returns blob sha/size/bucket/key, no PUT to GitHub.
4. `workflow/.env.example` — declare `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`,
   `R2_ENDPOINT_URL`, `R2_BUCKET_NAME`, `R2_OBJECT_KEY` (names only, bound at deploy time).
5. `README.md` — four workflows bullet for `sync-testlog-to-r2`; test count + new table rows;
   env-var→secret table gains the four R2 secrets (`r2_access_key_id`, `r2_secret_access_key`,
   `r2_endpoint_url`, `r2_bucket_name_docs`); deploy steps mention the R2 secrets.
6. Verify: `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker -q`
   → 28 + new tests passed; `... python -c "import boto3"` resolves.
7. Wrap-up: move `SPEC.md`/`IMPLEMENTATION_PLAN.md` to
   `archive/SPEC.20261212b.md` / `archive/IMPLEMENTATION_PLAN.20261212b.md` (the `20261212`
   names are taken by PR #4); commit and push `filesR2`; open a draft PR.

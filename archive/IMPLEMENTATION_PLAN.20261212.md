# IMPLEMENTATION PLAN — Drop base64_content from download-testlog; document the Studio deployment

1. `workflow/apps/worker/src/worker/workflows/download_testlog.py`
   - Remove `base64_content` from `DownloadTestLogOutput` and from the constructor call in
     `run()`; keep `import base64` and the internal decode for `size_bytes`.
   - Rewrite the module docstring: the workbook is delivered via the Files API
     `file_id` + `signed_url` only; no inline base64 artifact, no upload-failure fallback.
2. `workflow/apps/worker/tests/test_download_testlog.py`
   - `test_download_returns_current_workbook`: drop the openpyxl reload of
     `result["base64_content"]`; assert `"base64_content" not in result` and compare
     `size_bytes` to the served bytes; remove now-unused `io`/`openpyxl`/`EXPECTED_HEADERS`
     imports.
   - `test_download_output_has_empty_file_id_when_upload_fails`: assert
     `"base64_content" not in result` instead of the inline-artifact fallback.
3. `README.md`
   - Update the `download-testlog` bullet, test-table rows 1 and 4, and rewrite
     "Getting the workbook out" as the single Files API approach.
   - Add "Deploying the worker on Mistral AI Studio": deployment settings table
     (repo `guili244540/documentation`, branch `filesCheck`, build dir `workflow`,
     Dockerfile `deploy/docker/Dockerfile.worker`, 1 replica), env-var→secret table
     (`GITHUB_TOKEN`/`FILES_API_KEY`/`GITHUB_LOG_OWNER`/`GITHUB_LOG_REPO` → `githubtoken`/
     `fileapikey`/`githubblogowner`/`githublogrepo`), the `purge-testlog-files` schedule
     (every 10 minutes) table, and a 5-step deploy guide.
   - Align cadence references with the deployed 10-min schedule: "every 5 min/~35 min"
     becomes "every 10 min/at most ~40 min".
4. Verify: `cd workflow/apps/worker && uv run pytest tests/test_download_testlog.py -q`
   → 4 passed; full suite minus the two uncollectable entrypoint modules → 24 passed.
5. Wrap-up: move `SPEC.md`/`IMPLEMENTATION_PLAN.md` to
   `archive/SPEC.20261212.md` / `archive/IMPLEMENTATION_PLAN.20261212.md`; commit and push
   `filesCheck`, draft PR #4.

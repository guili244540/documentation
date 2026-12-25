# IMPLEMENTATION_PLAN — Move env-var and skill helpers out of sync_testlog_to_r2.py

## File-by-file changes

1. `r2_common.py` — append `_pretty_json` and `_envvar_content` (verbatim bodies).
2. `r2_skills.py` (new) — `_skills_client`, `_fetch_skill`, `_skill_to_markdown`,
   `_skill_assets` (verbatim bodies), with its own module docstring and `os` import.
3. `sync_testlog_to_r2.py` — remove the six function definitions; import
   `_envvar_content` from `r2_common` and `_skills_client` from `r2_skills`; drop the
   now-unused `import os`.
4. No test changes.
5. Archive SPEC/IMPLEMENTATION_PLAN as `archive/SPEC.20261225e.md` and
   `archive/IMPLEMENTATION_PLAN.20261225e.md`.

## Order of work

1. Append the two env-var helpers to `r2_common.py`.
2. Create `r2_skills.py`.
3. Rewrite the import block of `sync_testlog_to_r2.py` and delete the six moved
   function blocks via exact-range replacement.
4. Run `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker`.
5. Archive spec/plan.

## Verification steps

- `grep -c 'def _' sync_testlog_to_r2.py` shows the moved functions are gone.
- 82 tests pass.
- `wc -l` on the three modules shows the main module ~340 lines.

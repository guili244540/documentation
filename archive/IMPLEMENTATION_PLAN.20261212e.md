# IMPLEMENTATION PLAN — Drop `SKILLS_API_KEY`

1. `sync_testlog_to_r2.py`: `_skills_client()` reads only `FILES_API_KEY` (fallback to
   `mistral_client()`); docstring updated.
2. Tests: `install_fake_skills` sets `FILES_API_KEY`; leak assertion uses `files-key`.
3. `workflow/.env.example`: remove the `SKILLS_API_KEY` entry. `README.md`: bullet says
   skills are fetched with `FILES_API_KEY`; remove the `SKILLS_API_KEY` env-table row
   and the `skillsapikey` mention in the deploy step.
4. Verify: no `SKILLS_API_KEY` outside `archive/`; suite → 46 passed.
5. Wrap-up: move `SPEC.md`/`IMPLEMENTATION_PLAN.md` to `archive/SPEC.20261212e.md` /
   `archive/IMPLEMENTATION_PLAN.20261212e.md`; commit and push `filesR2` (updates PR #5).

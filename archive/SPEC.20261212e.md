# SPEC — Drop `SKILLS_API_KEY`; skills backup uses `FILES_API_KEY`

- **Status:** done, 2026-12-12
- **Branch:** `filesR2` (PR #5)
- **Scope:** `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`,
  `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`, `workflow/.env.example`,
  `README.md`

## 1. Problem

The owner confirmed the workspace API key bound as `FILES_API_KEY` is the same key used
for the skills API, so a separate `SKILLS_API_KEY` is unnecessary.

## 2. Requirements

- `_skills_client()` uses `FILES_API_KEY` only (falling back to the app credential when
  unset); the `SKILLS_API_KEY` env var, its `.env.example` entry, its README table row
  and deploy-step mention are removed. Tests set `FILES_API_KEY` instead.
- No other behavior change; full worker suite passes. The Vibe skill never referenced
  `SKILLS_API_KEY`, so it is unchanged.

## 3. Acceptance criteria

- No `SKILLS_API_KEY`/`skillsapikey` references remain outside `archive/`.
- `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker -q` → 46 passed.

# SPEC — Fix real skills-backup crash: SDK list pagination wrapper

- **Status:** done, 2026-12-12
- **Branch:** `filesR2` (PR #5)
- **Scope:** `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`,
  `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`

## 1. Problem

Live runs kept failing every configured skill with `AttributeError` even after the
`definition=None` guard. Real root cause (confirmed against the SDK source):
`client.beta.skills.list_async` does NOT return the page. It returns the pagination
wrapper `models.SkillsListResponse` with exactly two members — `result`
(the `ListSkillsResponse` page holding `data`/`next_page_token`) and `next` (an async
callable yielding the next wrapper or `None`). The code read `response.data` /
`response.next_page_token` directly on the wrapper, so `AttributeError` fired before any
GetSkill call — matching the logs (one `GET /v2/skills` 200 per skill, no follow-up GET).
The earlier `definition=None` diagnosis was wrong; the defensive guard stays (harmless).
The old test fake mimicked a flat page, so the tests validated a fictional SDK surface.

## 2. Requirements

- `_fetch_skill` iterates the wrapper correctly: `page = await list_async(...)`,
  `page.result.data`, `page = await page.next()` until `None`.
- `FakeSkillsAPI.list_async` returns the real wrapper shape (`result` + async `next`),
  so a regression to flat access fails the tests.
- Full suite passes.

## 3. Acceptance criteria

- `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker -q` → 47 passed.

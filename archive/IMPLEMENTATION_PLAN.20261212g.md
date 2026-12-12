# IMPLEMENTATION PLAN — Fix real skills-backup crash: SDK list pagination wrapper

1. `sync_testlog_to_r2.py::_fetch_skill`: use `page = await client.beta.skills.list_async(page_size=100)`;
   loop `for skill in page.result.data or []` … `page = await page.next()`; keep the
   concrete-version GetSkill (`version=latest_version or version`) and the
   `no_definition` guard.
2. Tests: `FakeSkillsAPI.list_async` returns `SimpleNamespace(result=<page>, next=<async fn → None>)`.
3. Verify: suite → 47 passed (a flat-`.data` regression now fails the tests).
4. Wrap-up: move SPEC/PLAN to `archive/SPEC.20261212g.md` / `archive/IMPLEMENTATION_PLAN.20261212g.md`;
   commit and push `filesR2` (updates PR #5).

# IMPLEMENTATION PLAN — Fix skills-backup AttributeError; list backed-up skills in chat reply

1. `sync_testlog_to_r2.py`
   - `_fetch_skill`: `get_async(skill_id=..., version=skill.latest_version or skill.version)`.
   - Activity loop: `definition is None` → `failed.append("<name>:no_definition")`, continue.
   - `_skill_to_markdown`: defensive `getattr` for definition/description/body.
2. Tests: `FakeSkillsAPI` list entries carry `latest_version`; get supports
   `no_definition` spec; new test `test_skill_without_definition_is_recorded_not_crashing`.
3. README: 47 tests, new table row 47, failure reasons in the sync bullet.
4. Vibe skill `sync-testlog-to-r2` v4: reply lists each `skills_backed_up` name as a bullet.
5. Verify: suite → 47 passed.
6. Wrap-up: move SPEC/PLAN to `archive/SPEC.20261212f.md` / `archive/IMPLEMENTATION_PLAN.20261212f.md`;
   commit and push `filesR2` (updates PR #5).

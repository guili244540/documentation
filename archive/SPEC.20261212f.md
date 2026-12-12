# SPEC — Fix skills-backup AttributeError; list backed-up skills in the chat reply

- **Status:** done, 2026-12-12
- **Branch:** `filesR2` (PR #5)
- **Scope:** `workflow/apps/worker/src/worker/workflows/sync_testlog_to_r2.py`,
  `workflow/apps/worker/tests/test_sync_testlog_to_r2.py`, `README.md`,
  Vibe skill `sync-testlog-to-r2`

## 1. Problem

A live `sync-testlog-to-r2` run backed up the workbook but failed all three configured
skills with `AttributeError`. Root cause: the SDK models `Skill.definition` as optional
(default `None`), and `_skill_to_markdown` accessed `definition.description` directly;
when the GetSkill response carries no definition, that raises
`AttributeError: 'NoneType' object has no attribute 'description'` (reproduced locally).
The docs also state the list endpoint only projects `definition.description` — body and
assets must be read per skill via GetSkill at a concrete version.

## 2. Requirements

- `_fetch_skill` fetches the full definition at a concrete version
  (`latest_version` from the list entry, falling back to its `version`).
- A skill whose response has `definition=None` is recorded as `<name>:no_definition` in
  `skills_failed`; no `AttributeError` can escape. `_skill_to_markdown` uses defensive
  `getattr` throughout.
- The Vibe skill reply explicitly lists each successfully backed-up skill by name from
  `skills_backed_up`, plus any `skills_failed` reasons.
- Regression test: skill with `definition=None` → `no_definition` in `skills_failed`,
  run succeeds, nothing uploaded. Full suite passes.

## 3. Acceptance criteria

- `cd workflow && bash tools/uv.sh run --all-packages pytest apps/worker -q` → 47 passed.
- README updated (test count/row, failure reasons); Vibe skill published as v4.

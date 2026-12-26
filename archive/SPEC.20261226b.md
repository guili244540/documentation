# SPEC — Rename `github_log_client.py` and `update_github_log.py` to the qa_records theme

## Requirements

Continue the qa_records naming theme with two module file renames (owner-confirmed):
- `github_log_client.py` → `qa_records_client.py`
- `update_github_log.py` → `update_qa_records.py`
- `test_update_github_log.py` → `test_update_qa_records.py` (follows its module; other
  test files import fixtures from it by module name)

## Scope decisions

- **Rename:** module file names and every reference to them — imports, module-attribute
  accesses (`update_github_log._github_config()`), cross-test-file fixture imports
  (`from test_update_github_log import ...`), docstring/comment path mentions,
  tests/README.md File column, `.env.example` path comment.
- **Keep (contracts):** all workflow/activity name strings (`update-github-log`,
  `github-read-testlog`, ...), class names (`UpdateGitHubLog`, `UpdateGitHubLogInput/
  Output` — no `testlog` token, out of this scope), env var names (`GITHUB_LOG_*`),
  the `Test Log` sheet name, `test_id` family. Archive stays untouched.
- Module renames are safe per earlier analysis: no string-literal module paths,
  package-based workflow discovery, directory-based lint/Docker config.

## Constraints

- Local session: file edits only, plain `mv`, no git state changes.
- README files must stay in sync with code (repo rule).
- Replacement order matters: `test_update_github_log` before `update_github_log`
  (word-boundary would not match inside the longer token).

## Acceptance criteria

1. All 82 worker tests pass.
2. No `github_log_client` / `update_github_log` / `test_update_github_log` tokens
   remain outside `archive/` (hyphenated `update-github-log` strings excluded).
3. tests/README.md and `.env.example` reference the new file names.
4. SPEC/PLAN archived with `20261226b` midfix (same-day suffix convention).

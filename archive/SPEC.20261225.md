# SPEC — Move the worker test table out of the root README

## Requirements

- The 82-row per-test table currently in the root `README.md` ("Worker test suite"
  section) is moved to `workflow/apps/worker/tests/README.md`.
- The root `README.md` keeps a short "Worker test suite" subsection: the test
  count/summary sentence and a relative link to the new file.
- No test names, rows, or wording inside the table change — pure relocation.

## Constraints

- Only two files change: `README.md` (edited) and
  `workflow/apps/worker/tests/README.md` (new).
- The link from the root README must work when rendered on GitHub
  (relative path `workflow/apps/worker/tests/README.md`).

## Acceptance criteria

- `workflow/apps/worker/tests/README.md` contains the full table (rows 1-81
  plus the parametrization note).
- Root `README.md` no longer contains the table but links to it.
- No other content in the root README is altered.

## Decisions

- Location: `workflow/apps/worker/tests/README.md` — the table documents the
  tests, so it lives with them and renders automatically when browsing the
  folder on GitHub.

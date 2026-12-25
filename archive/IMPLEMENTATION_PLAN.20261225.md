# IMPLEMENTATION_PLAN — Move the worker test table out of the root README

## File-by-file changes

1. Create `workflow/apps/worker/tests/README.md` with a heading and the full
   test-suite table copied verbatim from the root README (82 tests, rows 1-81
   plus the parametrization footnote).
2. Edit root `README.md`: replace the table block in the "Worker test suite"
   section with the summary sentence plus a relative link to
   `workflow/apps/worker/tests/README.md`.

## Order of work

1. Create the new tests README (no dependencies).
2. Edit the root README to remove the table and add the pointer.
3. Verify: table gone from root README, present in new file, link path correct,
   `git diff` touches only the two files.

## Verification steps

- `grep -c '^| ' README.md` shows no test rows remain.
- `grep -c '^| ' workflow/apps/worker/tests/README.md` shows 81 table rows.
- `git status --short` lists exactly the two files.

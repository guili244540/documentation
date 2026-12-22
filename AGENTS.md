# Git policy

Read-only git commands (status, diff, log, show, etc.) are allowed and encouraged
for inspecting the repository.

## Local coding sessions
Do not commit, push, create branches, stash, or otherwise modify git state.
In local sessions, make file edits only and leave the repository in a
dirty working state; the owner handles all state-changing git operations.
Never assume whether changes are committed; check `git status` first.

## Remote coding sessions (Vibe Code Web sandboxes)
In remote coding sessions (Vibe Code Web sandboxes), creating a working
branch, committing (commits are allowed without the user confirmation) to it is allowed.
Opening a pull request is allowed as the final step of the task. Never push directly to main.
The owner handles promoting integration branches to `main`.

Before creating a branch, the agent must ask the owner a branch name.

Before committing (and especially before pushing), verify the branch is
still usable:

1. Check the current branch (`git branch --show-current`) and the state
   of its pull request (`gh pr view <branch> --json state`).
2. If the PR was already merged (or the branch was deleted), do not
   push to it: create a fresh branch cut from the up-to-date base
   branch (`origin/main`) and move the commits there (rebase), then open a new PR.

This avoids a common failure mode: the owner merges a PR while the agent
is still working, so a later commit lands on a dead branch and never
reaches `main`.

The owner can overrule these rules. When the owner asks to keep working on a
branch that was already merged into `main` (with or without a PR) or deleted,
the agent must warn the owner about the risk above and ask for confirmation
before committing or pushing to that branch.

# README sync

After any change, check the information in `README.md` against the actual
code and update it accordingly, so `README.md` always stays in sync with the
code (workflow names, retention ages, run commands, and so on).

# Spec and plan files

Before starting an implementation, create `SPEC.md` (requirements,
constraints, acceptance criteria, decisions) and `IMPLEMENTATION_PLAN.md`
(file-by-file changes, order of work, verification steps) at the repository
root, and work from them.

When the implementation is done, move both files into `archive/` and rename
them with the completion date as a midfix — `SPEC.<yyyymmdd>.md` and
`IMPLEMENTATION_PLAN.<yyyymmdd>.md` (e.g. `SPEC.20261123.md`) — so the root
only ever holds the spec and plan of the work currently in progress.

# Python Project Conventions

## Code Structure & Cleanliness
- **Small, single-purpose functions:** Extract helper functions whenever a block of logic requires a section comment or exceeds ~25 lines.
- **Flat control flow:** Use early returns (guard clauses) instead of nested `if/else` blocks. Keep indentation <= 3 levels.
- **Pure logic vs. I/O:** Keep business logic and data transformations pure; isolate file I/O, HTTP calls, and DB queries at the edges.
- **Data structures:** Use `@dataclass` or Pydantic models instead of untyped dictionaries or heavy stateful classes.

## Typing, Naming & Idioms
- **Strict typing:** Annotate all function parameters and return types using Python 3.10+ syntax (`list[str]`, `X | None`). Never use `Any`.
- **Naming:** Use `snake_case` for functions/variables, `PascalCase` for classes, and `UPPER_SNAKE_CASE` for constants. Prefix booleans with `is_`, `has_`, or `can_`.
- **Exceptions:** Catch specific exceptions only (`except ValueError:`). Never use bare `except:` or swallow errors silently. Chain exceptions with `raise ... from err`.
- **Standard library idioms:** Use `pathlib.Path` for file paths and `with` context managers for all resources.
- **Comments:** Do not write comments explaining *what* the code does. Only document *why* a non-obvious constraint or workaround exists.

## Mandatory Verification Before Finishing
After modifying Python files, always run these commands and fix any errors before finishing:
1. `ruff check --fix . && ruff format .`
2. `mypy .` (or `pyright`)
3. `pytest`

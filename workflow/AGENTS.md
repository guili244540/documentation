# Python Project Conventions

Scope: all first-party Python in this workspace — `apps/` and `packages/py/`
(the uv workspace members), including their tests. These conventions do not
apply to `.agents/`: the capability skills there are vendored toolkit
distribution, replaced on capability upgrades, and deliberately deviate from
these rules.

## Code Structure & Cleanliness
- **Small, single-purpose functions:** Extract helper functions whenever a block of logic requires a section comment or exceeds ~25 lines.
- **Flat control flow:** Use early returns (guard clauses) instead of nested `if/else` blocks. Keep indentation <= 3 levels.
- **Pure logic vs. I/O:** Keep business logic and data transformations pure; isolate file I/O, HTTP calls, and DB queries at the edges.
- **Data structures:** Use `@dataclass` or Pydantic models instead of untyped dictionaries or heavy stateful classes.

## Typing, Naming & Idioms
- **Strict typing:** Annotate all function parameters and return types using Python 3.10+ syntax (`list[str]`, `X | None`). Avoid `Any`; accept it only at SDK or framework boundaries that cannot be typed (e.g. pydantic-settings sources, untyped SDK responses), with a comment explaining why.
- **Naming:** Use `snake_case` for functions/variables, `PascalCase` for classes, and `UPPER_SNAKE_CASE` for constants. Prefix booleans with `is_`, `has_`, or `can_`.
- **Exceptions:** Catch specific exceptions only (`except ValueError:`). Never use bare `except:` or swallow errors silently. Chain exceptions with `raise ... from err`.
- **Standard library idioms:** Use `pathlib.Path` for file paths and `with` context managers for all resources.
- **Comments:** Do not write comments explaining *what* the code does. Only document *why* a non-obvious constraint or workaround exists.

## Mandatory Verification Before Finishing

After modifying Python files, run the following from the `workflow/` directory
and fix any errors before finishing:

1. Tests: `bash tools/uv.sh run --all-packages pytest <package>` for each
   package you changed (e.g. `apps/worker`, `packages/py/utils`).
2. Workflow lint: `nx run worker:semgrep` for changes under
   `apps/worker/src/worker/workflows/` (determinism and Workflows SDK rules).
3. `ruff check --fix .`, `ruff format .` and `mypy .` are not yet available:
   neither tool is in the workspace dev dependencies. Once they are added, run
   them through the same `bash tools/uv.sh run --all-packages ...` wrapper.

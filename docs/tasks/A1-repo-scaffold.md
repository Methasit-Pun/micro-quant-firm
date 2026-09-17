# A1 — Repo scaffold, tooling, CI

| | |
|---|---|
| **Version** | v0.1 |
| **Epic** | A — Foundation |
| **Size** | S (half a day) |
| **Depends on** | — |
| **Blocks** | everything |

## Objective

Create the Python project skeleton with the quality gates that every later task assumes exist.

## Why it matters

The architectural guarantees in this project (no look-ahead, one-way layer dependencies,
reproducibility) are enforced by tooling, not by memory. If the tooling is not in place from
task one, the guarantees are aspirational.

## Scope

**In:** package layout, dependency management, linting, typing, testing, pre-commit, CI workflow,
import-linter contracts, `.gitignore`.
**Out:** any business logic, any data.

## Detailed requirements

1. **Layout** exactly as [ARCHITECTURE.md §2](../ARCHITECTURE.md) specifies, with empty
   `__init__.py` packages for `config, data, universe, features, market, backtest, risk,
   strategy, validation, reporting`.
2. **`pyproject.toml`** with `src` layout, Python 3.11+, and a `mqf` console script entry point.
   Pin: `duckdb`, `polars`, `pyarrow`, `pydantic>=2`, `typer`, `httpx`, `structlog`.
   Dev: `pytest`, `pytest-cov`, `ruff`, `mypy`, `import-linter`, `pre-commit`, `freezegun`.
3. **`mypy`** in strict mode over `src/mqf`. No `Any` in public signatures.
4. **`ruff`** with line length 100, isort rules on, and docstring rules on public functions.
5. **`import-linter` contracts** in `pyproject.toml`, enforced in CI:
   - Layered contract: `reporting > validation > backtest > risk > features > universe > data`
     (higher may import lower, never the reverse).
   - Forbidden contract: `features`, `backtest`, `strategy`, `validation` may not import
     `data.sources` or `data.ingest` — research code reads through `data.store` only.
   - Forbidden contract: nothing outside `market` may define a fee, lot size, or tick constant.
6. **`pytest`** configured with markers `unit`, `golden`, `integration`, `slow`, and coverage
   reporting. `integration` and `slow` excluded from the default run.
7. **CI** (GitHub Actions or equivalent) running: ruff, mypy, import-linter, pytest with coverage
   on push. Fails the build on any of them.
8. **`.gitignore`** must exclude `data/`, `runs/`, `*.duckdb`, `.env`, and notebook checkpoints.
   No market data and no run artifacts are ever committed.
9. **`structlog`** configured for JSON logs to file and human-readable logs to console, with a
   redaction processor stub (used from v3.0 onward for credentials).

## Acceptance criteria

- [ ] `pip install -e ".[dev]"` then `pytest` runs green on an empty test suite
- [ ] `mypy --strict src/mqf` passes
- [ ] `ruff check .` passes
- [ ] `lint-imports` passes and **fails** when a deliberate violating import is added (prove it
      with a test-only commit, then revert)
- [ ] `mqf --help` prints (may list no commands yet)
- [ ] CI runs all four gates on a pull request

## Traps

- Do not use a flat layout. The `src` layout prevents the classic "tests pass locally because
  they import the working directory" failure.
- The import-linter contracts are the enforcement mechanism for the whole architecture. Write
  them now, while there is nothing to fix.

## Config touched

None. `config/` files are created in [A2](A2-config-system.md).

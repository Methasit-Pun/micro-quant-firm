.PHONY: lint typecheck import-lint test coverage-gate smoke check

lint:
	ruff check .

typecheck:
	mypy --strict src/mqf

import-lint:
	lint-imports

# Fast loop: unit + golden tests only (excludes integration/slow/smoke).
test:
	pytest -m "not integration and not slow"

# NFR5, enforced not aspired to: backtest/, risk/, data/store/ must each hold
# >=80% line coverage or the build fails. One test run produces the coverage
# data; three report-only passes check it per package, since coverage.py has
# no native per-package --fail-under.
coverage-gate:
	pytest -m "not integration and not slow" --cov --cov-report=term-missing --cov-report=xml
	coverage report --fail-under=80 --include="src/mqf/backtest/*"
	coverage report --fail-under=80 --include="src/mqf/risk/*"
	coverage report --fail-under=80 --include="src/mqf/data/store/*"

# Ingests ~2 years of REAL data for ~30 real SET symbols via yfinance and runs
# the reversal_midcap reference strategy end to end. Never run on real data
# gave false confidence before: unit/golden tests only ever see small,
# hand-built synthetic fixtures, which never surfaced (for example) a null
# traded-value column from a real source or a real drawdown large enough to
# hit the kill switch. This is slow and makes a real network call, so it is
# excluded from `make test` and `pytest`'s default run -- but it is a
# required, blocking CI job (see .github/workflows/ci.yml), not optional.
smoke:
	pytest -m smoke -v

check: lint typecheck import-lint coverage-gate

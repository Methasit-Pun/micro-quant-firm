"""G1 -- IS/OOS splits, embargo, walk-forward, and the held-out final period.

See docs/tasks/G1-validation-splits.md. This module is pure date arithmetic:
no I/O, no backtest execution (that is `runner.py`), so it is trivially unit
testable and its output is deterministic given only its inputs (requirement 6).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from mqf.backtest.types import DateWindow
from mqf.features.registry import get_feature
from mqf.strategy.spec import StrategySpec

DEFAULT_EMBARGO_DAYS = 21
DEFAULT_HOLDOUT_MONTHS = 12


@dataclass(frozen=True)
class Split:
    name: str
    train: DateWindow
    test: DateWindow
    embargo_days: int


def _add_months(d: date, months: int) -> date:
    """Calendar-month addition with day clamped to the target month's length."""
    total = d.month - 1 + months
    year = d.year + total // 12
    month = total % 12 + 1
    day = min(d.day, _days_in_month(year, month))
    return date(year, month, day)


def _days_in_month(year: int, month: int) -> int:
    if month == 12:
        return (date(year + 1, 1, 1) - date(year, 12, 1)).days
    return (date(year, month + 1, 1) - date(year, month, 1)).days


def compute_min_embargo_days(spec: StrategySpec) -> int:
    """Max declared feature lookback (in trading days) across the spec's features.

    The embargo must be at least this long (G1 requirement 1): a feature with
    this lookback, computed at the first test-period date, would otherwise
    pull training-period data into the "out of sample" evaluation.
    """
    max_lookback = 0
    for fref in spec.features:
        cls = get_feature(fref.name)
        lookback = getattr(cls(), "lookback_days", 0)
        max_lookback = max(max_lookback, int(lookback))
    return max_lookback


def validate_embargo(embargo_days: int, spec: StrategySpec) -> list[str]:
    """Return human-readable warnings if `embargo_days` is shorter than the spec needs."""
    min_required = compute_min_embargo_days(spec)
    if embargo_days < min_required:
        return [
            f"configured embargo_days={embargo_days} is shorter than the spec's max feature "
            f"lookback={min_required} trading days; the first test-period observations will "
            "leak training-period data through that feature."
        ]
    return []


def simple_split(window: DateWindow, test_fraction: float, embargo_days: int) -> Split:
    """One in-sample/out-of-sample split with an embargo gap between them.

    `test_fraction` applies to the total window length in calendar days;
    the embargo is carved out of the train side so the test window's length
    is exactly `test_fraction * window_length`.
    """
    if not 0.0 < test_fraction < 1.0:
        raise ValueError(f"test_fraction must be in (0, 1), got {test_fraction}")
    total_days = (window.end - window.start).days
    test_days = max(1, round(total_days * test_fraction))
    test_start = window.end - timedelta(days=test_days)
    train_end = test_start - timedelta(days=embargo_days)
    if train_end <= window.start:
        raise ValueError(
            f"embargo_days={embargo_days} and test_fraction={test_fraction} leave no room "
            f"for a training window in [{window.start}, {window.end}]"
        )
    return Split(
        name="simple",
        train=DateWindow(start=window.start, end=train_end),
        test=DateWindow(start=test_start, end=window.end),
        embargo_days=embargo_days,
    )


def walk_forward(
    window: DateWindow,
    train_months: int,
    test_months: int,
    step_months: int,
    embargo_days: int,
) -> list[Split]:
    """Rolling walk-forward: fixed train-window length, sliding forward by `step_months`.

    Tiles `window` into consecutive, non-overlapping test segments when
    `step_months == test_months` (the recommended default; see the task's
    Traps section on short test windows).
    """
    splits: list[Split] = []
    train_start = window.start
    idx = 0
    while True:
        train_end = _add_months(train_start, train_months)
        test_start = train_end + timedelta(days=embargo_days)
        test_end = _add_months(test_start, test_months)
        if test_end > window.end:
            break
        splits.append(
            Split(
                name=f"walk_forward[{idx}]",
                train=DateWindow(start=train_start, end=train_end),
                test=DateWindow(start=test_start, end=test_end),
                embargo_days=embargo_days,
            )
        )
        train_start = _add_months(train_start, step_months)
        idx += 1
    return splits


def anchored_walk_forward(
    window: DateWindow,
    initial_train_months: int,
    test_months: int,
    embargo_days: int,
) -> list[Split]:
    """Expanding-window walk-forward: train always starts at `window.start`."""
    splits: list[Split] = []
    train_end = _add_months(window.start, initial_train_months)
    idx = 0
    while True:
        test_start = train_end + timedelta(days=embargo_days)
        test_end = _add_months(test_start, test_months)
        if test_end > window.end:
            break
        splits.append(
            Split(
                name=f"anchored[{idx}]",
                train=DateWindow(start=window.start, end=train_end),
                test=DateWindow(start=test_start, end=test_end),
                embargo_days=embargo_days,
            )
        )
        train_end = _add_months(train_end, test_months)
        idx += 1
    return splits


def split_holdout(window: DateWindow, holdout_months: int) -> tuple[DateWindow, DateWindow]:
    """Split `window` into (routine, holdout): the last `holdout_months` are the holdout.

    The holdout is not read-protected (that would be unenforceable on a
    single operator's own machine, per G1 requirement 4) -- it is simply
    excluded from the window every routine run is handed. Passing
    `--use-holdout` at the CLI is what makes a read of it visible and counted
    (see `mqf.validation.trials`).
    """
    if holdout_months <= 0:
        return window, DateWindow(start=window.end, end=window.end)
    cutoff = _add_months(window.end, -holdout_months)
    if cutoff <= window.start:
        raise ValueError(
            f"holdout_months={holdout_months} leaves no routine window in "
            f"[{window.start}, {window.end}]"
        )
    return DateWindow(start=window.start, end=cutoff), DateWindow(start=cutoff, end=window.end)

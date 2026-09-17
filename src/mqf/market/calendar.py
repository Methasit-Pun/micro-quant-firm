"""Trading calendar helpers (B5).

``TradingCalendar`` is an in-memory representation of SET trading days loaded
from ``dim_trading_calendar``. The module-level functions delegate to a
singleton that must be initialised once via :func:`init_calendar` before use.

Usage::

    from mqf.data.store.schema import get_connection
    from mqf.market.calendar import init_calendar, load_calendar, is_trading_day

    with get_connection(store_path, read_only=True) as conn:
        cal = load_calendar(conn)
    init_calendar(cal)

    assert is_trading_day(date(2024, 1, 1)) is False  # New Year's Day

These helpers are the **only** sanctioned way to move between dates in the
system. No component may infer trading days from price-data presence, because
data gaps and holidays are then indistinguishable (B5 requirement).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import yaml

from mqf.logging import get_logger

logger = get_logger(__name__)

_FIXTURES_DIR = Path(__file__).parent / "fixtures"
_HOLIDAYS_FIXTURE = _FIXTURES_DIR / "set_holidays.yaml"


@dataclass(frozen=True)
class CalendarRecord:
    """One row of ``dim_trading_calendar``."""

    calendar_date: date
    is_trading_day: bool
    session: str  # FULL | HALF | CLOSED
    holiday_name: str | None
    derived: bool


class TradingCalendar:
    """In-memory SET trading calendar.

    Iteration over dates uses a sorted list for O(n) range queries;
    single-day lookups use a set for O(1).
    """

    def __init__(self, records: list[CalendarRecord]) -> None:
        self._records_by_date: dict[date, CalendarRecord] = {
            r.calendar_date: r for r in records
        }
        self._trading_days: frozenset[date] = frozenset(
            r.calendar_date for r in records if r.is_trading_day
        )
        self._sorted_trading_days: list[date] = sorted(self._trading_days)

    # ── Public read API ───────────────────────────────────────────────────────

    def is_trading_day(self, d: date) -> bool:
        """True if *d* is a SET trading day (not a holiday, weekend, or closure)."""
        return d in self._trading_days

    def session(self, d: date) -> str:
        """Session type for *d*: FULL, HALF, or CLOSED."""
        rec = self._records_by_date.get(d)
        if rec is None:
            # Weekend or date outside calendar range
            return "CLOSED" if d.weekday() >= 5 else "FULL"
        return rec.session

    def next_trading_day(self, d: date, n: int = 1) -> date:
        """Return the *n*-th trading day strictly after *d*."""
        if n <= 0:
            raise ValueError("n must be >= 1")
        idx = self._bisect_right(d)
        if idx + n - 1 >= len(self._sorted_trading_days):
            raise ValueError(
                f"Not enough trading days in calendar after {d} (need {n} more)"
            )
        return self._sorted_trading_days[idx + n - 1]

    def prev_trading_day(self, d: date, n: int = 1) -> date:
        """Return the *n*-th trading day strictly before *d*."""
        if n <= 0:
            raise ValueError("n must be >= 1")
        idx = self._bisect_left(d)
        if idx - n < 0:
            raise ValueError(
                f"Not enough trading days in calendar before {d} (need {n} more)"
            )
        return self._sorted_trading_days[idx - n]

    def trading_days_between(self, start: date, end: date) -> list[date]:
        """All trading days in the closed interval [*start*, *end*]."""
        lo = self._bisect_left_inclusive(start)
        hi = self._bisect_right_inclusive(end)
        return self._sorted_trading_days[lo:hi]

    def trading_day_offset(self, d: date, n: int) -> date:
        """Return the trading day *n* days offset from *d* (positive = forward, negative = back).

        If *d* is not a trading day, offset is counted from the nearest prior
        trading day (for n >= 0) or the nearest next trading day (for n < 0).
        """
        if n == 0:
            if d in self._trading_days:
                return d
            return self.prev_trading_day(d + timedelta(days=1), 1)
        if n > 0:
            base = d if d in self._trading_days else self.prev_trading_day(d + timedelta(days=1), 1)
            return self.next_trading_day(base, n)
        # n < 0
        base = d if d in self._trading_days else self.next_trading_day(d, 1)
        return self.prev_trading_day(base, abs(n))

    def min_date(self) -> date | None:
        return self._sorted_trading_days[0] if self._sorted_trading_days else None

    def max_date(self) -> date | None:
        return self._sorted_trading_days[-1] if self._sorted_trading_days else None

    def to_records(self) -> list[CalendarRecord]:
        return sorted(self._records_by_date.values(), key=lambda r: r.calendar_date)

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _bisect_left(self, d: date) -> int:
        """Index of the first trading day < *d*."""
        import bisect

        return bisect.bisect_left(self._sorted_trading_days, d)

    def _bisect_right(self, d: date) -> int:
        """Index of the first trading day > *d*."""
        import bisect

        return bisect.bisect_right(self._sorted_trading_days, d)

    def _bisect_left_inclusive(self, d: date) -> int:
        """Index of the first trading day >= *d*."""
        import bisect

        return bisect.bisect_left(self._sorted_trading_days, d)

    def _bisect_right_inclusive(self, d: date) -> int:
        """Index one past the last trading day <= *d*."""
        import bisect

        return bisect.bisect_right(self._sorted_trading_days, d)


# ─────────────────────────────────────────────────────────────────────────────
# Singleton and module-level function API
# ─────────────────────────────────────────────────────────────────────────────

_calendar: TradingCalendar | None = None


def init_calendar(cal: TradingCalendar) -> None:
    """Install *cal* as the module-level singleton."""
    global _calendar
    _calendar = cal
    logger.debug(
        "calendar_initialised",
        trading_days=len(cal._trading_days),
        min_date=str(cal.min_date()),
        max_date=str(cal.max_date()),
    )


def get_calendar() -> TradingCalendar:
    """Return the initialised singleton.

    Raises:
        RuntimeError: if :func:`init_calendar` has not been called yet.
    """
    if _calendar is None:
        raise RuntimeError(
            "TradingCalendar not initialised. "
            "Call init_calendar(load_calendar(conn)) before using calendar helpers."
        )
    return _calendar


def load_calendar(conn: Any) -> TradingCalendar:
    """Load ``dim_trading_calendar`` from *conn* into a :class:`TradingCalendar`."""
    rows = conn.execute(
        "SELECT calendar_date, is_trading_day, session, holiday_name, derived "
        "FROM dim_trading_calendar ORDER BY calendar_date"
    ).fetchall()
    records = [
        CalendarRecord(
            calendar_date=r[0],
            is_trading_day=bool(r[1]),
            session=r[2],
            holiday_name=r[3],
            derived=bool(r[4]),
        )
        for r in rows
    ]
    return TradingCalendar(records)


def build_calendar_from_fixture(
    start: date,
    end: date,
    fixture_path: Path | None = None,
) -> TradingCalendar:
    """Build a :class:`TradingCalendar` from the SET holiday fixture YAML.

    Weekends are always CLOSED. Known holidays from the fixture are CLOSED (or
    HALF for marked half-sessions). All other weekdays are FULL trading days.
    This is used for the initial bootstrap (before price data is available) and
    in tests.
    """
    fixture_path = fixture_path or _HOLIDAYS_FIXTURE
    holidays = _load_holidays_fixture(fixture_path)

    records: list[CalendarRecord] = []
    current = start
    while current <= end:
        if current.weekday() >= 5:  # Saturday=5, Sunday=6
            records.append(
                CalendarRecord(
                    calendar_date=current,
                    is_trading_day=False,
                    session="CLOSED",
                    holiday_name=None,
                    derived=False,
                )
            )
        elif current in holidays:
            name, session = holidays[current]
            records.append(
                CalendarRecord(
                    calendar_date=current,
                    is_trading_day=(session == "HALF"),
                    session=session,
                    holiday_name=name,
                    derived=False,
                )
            )
        else:
            records.append(
                CalendarRecord(
                    calendar_date=current,
                    is_trading_day=True,
                    session="FULL",
                    holiday_name=None,
                    derived=False,
                )
            )
        current += timedelta(days=1)

    return TradingCalendar(records)


def _load_holidays_fixture(path: Path) -> dict[date, tuple[str, str]]:
    """Load the YAML holiday fixture into a ``{date: (name, session)}`` mapping."""
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f)

    result: dict[date, tuple[str, str]] = {}
    for _year, entries in (data.get("holidays") or {}).items():
        if not entries:
            continue
        for entry in entries:
            d = date.fromisoformat(entry["date"])
            session = entry.get("session", "CLOSED")
            result[d] = (entry.get("name", ""), session)
    return result


# ─────────────────────────────────────────────────────────────────────────────
# Module-level convenience wrappers (require init_calendar to have been called)
# ─────────────────────────────────────────────────────────────────────────────


def is_trading_day(d: date) -> bool:
    """True if *d* is a SET trading day."""
    return get_calendar().is_trading_day(d)


def next_trading_day(d: date, n: int = 1) -> date:
    """The *n*-th trading day strictly after *d*."""
    return get_calendar().next_trading_day(d, n)


def prev_trading_day(d: date, n: int = 1) -> date:
    """The *n*-th trading day strictly before *d*."""
    return get_calendar().prev_trading_day(d, n)


def trading_days_between(start: date, end: date) -> list[date]:
    """All trading days in the closed interval [*start*, *end*]."""
    return get_calendar().trading_days_between(start, end)


def trading_day_offset(d: date, n: int) -> date:
    """Trading day *n* business days from *d* (positive = forward, negative = back)."""
    return get_calendar().trading_day_offset(d, n)

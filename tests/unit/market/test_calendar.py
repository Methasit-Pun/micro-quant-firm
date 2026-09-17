"""Tests for TradingCalendar and the SET holiday fixture (B5)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from mqf.market.calendar import (
    CalendarRecord,
    TradingCalendar,
    build_calendar_from_fixture,
    get_calendar,
    init_calendar,
    is_trading_day,
    next_trading_day,
    prev_trading_day,
    trading_day_offset,
    trading_days_between,
)


# ── Fixture helpers ────────────────────────────────────────────────────────────

def _make_cal(records: list[CalendarRecord]) -> TradingCalendar:
    return TradingCalendar(records)


def _full_day(d: date) -> CalendarRecord:
    return CalendarRecord(
        calendar_date=d, is_trading_day=True, session="FULL",
        holiday_name=None, derived=False,
    )


def _closed_day(d: date, name: str | None = None) -> CalendarRecord:
    return CalendarRecord(
        calendar_date=d, is_trading_day=False, session="CLOSED",
        holiday_name=name, derived=False,
    )


def _half_day(d: date, name: str) -> CalendarRecord:
    return CalendarRecord(
        calendar_date=d, is_trading_day=True, session="HALF",
        holiday_name=name, derived=False,
    )


# ── Basic queries ─────────────────────────────────────────────────────────────

def test_is_trading_day_true_for_weekday():
    cal = _make_cal([_full_day(date(2024, 1, 2))])  # Tuesday
    assert cal.is_trading_day(date(2024, 1, 2))


def test_is_trading_day_false_for_holiday():
    # New Year's Day 2024 = Monday
    cal = _make_cal([_closed_day(date(2024, 1, 1), "New Year's Day")])
    assert not cal.is_trading_day(date(2024, 1, 1))


def test_is_trading_day_false_for_saturday():
    # A Saturday not in any record
    cal = _make_cal([])
    # Saturday = weekday 5 — session() returns CLOSED; is_trading_day checks _trading_days set
    assert not cal.is_trading_day(date(2024, 1, 6))  # Saturday


def test_session_full():
    cal = _make_cal([_full_day(date(2024, 1, 2))])
    assert cal.session(date(2024, 1, 2)) == "FULL"


def test_session_half():
    # New Year's Eve is typically a HALF session
    d = date(2023, 12, 29)  # Last trading day of 2023 (Friday)
    cal = _make_cal([_half_day(d, "New Year's Eve")])
    assert cal.session(d) == "HALF"


def test_session_for_unknown_weekend():
    cal = _make_cal([])
    assert cal.session(date(2024, 1, 6)) == "CLOSED"  # Saturday


# ── next / prev trading day ───────────────────────────────────────────────────

def test_next_trading_day_simple():
    monday = date(2024, 1, 1)
    tuesday = date(2024, 1, 2)
    cal = _make_cal([_full_day(monday), _full_day(tuesday)])
    assert cal.next_trading_day(monday) == tuesday


def test_next_trading_day_n2():
    days = [date(2024, 1, i) for i in range(1, 6)]  # Mon–Fri
    cal = _make_cal([_full_day(d) for d in days])
    assert cal.next_trading_day(days[0], n=2) == days[2]


def test_next_trading_day_raises_when_not_enough():
    cal = _make_cal([_full_day(date(2024, 1, 1))])
    with pytest.raises(ValueError, match="Not enough trading days"):
        cal.next_trading_day(date(2024, 1, 1))


def test_prev_trading_day_simple():
    monday = date(2024, 1, 1)
    tuesday = date(2024, 1, 2)
    cal = _make_cal([_full_day(monday), _full_day(tuesday)])
    assert cal.prev_trading_day(tuesday) == monday


def test_prev_trading_day_n2():
    days = [date(2024, 1, i) for i in range(1, 6)]
    cal = _make_cal([_full_day(d) for d in days])
    assert cal.prev_trading_day(days[4], n=2) == days[2]


def test_prev_trading_day_raises_when_not_enough():
    cal = _make_cal([_full_day(date(2024, 1, 2))])
    with pytest.raises(ValueError, match="Not enough trading days"):
        cal.prev_trading_day(date(2024, 1, 2))


# ── trading_days_between ──────────────────────────────────────────────────────

def test_trading_days_between_inclusive():
    days = [date(2024, 1, i) for i in range(1, 6)]
    cal = _make_cal([_full_day(d) for d in days])
    result = cal.trading_days_between(days[1], days[3])
    assert result == days[1:4]


def test_trading_days_between_empty_range():
    cal = _make_cal([_full_day(date(2024, 1, 2))])
    result = cal.trading_days_between(date(2024, 1, 3), date(2024, 1, 4))
    assert result == []


# ── trading_day_offset ────────────────────────────────────────────────────────

def test_trading_day_offset_zero_on_trading_day():
    d = date(2024, 1, 2)
    cal = _make_cal([_full_day(d)])
    assert cal.trading_day_offset(d, 0) == d


def test_trading_day_offset_positive():
    days = [date(2024, 1, i) for i in range(1, 6)]
    cal = _make_cal([_full_day(d) for d in days])
    assert cal.trading_day_offset(days[0], 3) == days[3]


def test_trading_day_offset_negative():
    days = [date(2024, 1, i) for i in range(1, 6)]
    cal = _make_cal([_full_day(d) for d in days])
    assert cal.trading_day_offset(days[4], -2) == days[2]


# ── Songkran holiday is correct in the fixture ───────────────────────────────

def test_songkran_2024_is_closed():
    cal = build_calendar_from_fixture(date(2024, 4, 12), date(2024, 4, 19))
    # Songkran 2024: Apr 12–15 + Apr 16 (substitute holiday)
    # Apr 13–15 are standard Songkran; Apr 12 is Saturday (already closed)
    # Apr 16 is the substitute holiday for Apr 13 (Saturday)
    for d in (date(2024, 4, 13), date(2024, 4, 14), date(2024, 4, 15)):
        assert not cal.is_trading_day(d), f"Songkran {d} should be closed"


def test_new_years_day_is_closed_in_fixture():
    cal = build_calendar_from_fixture(date(2024, 1, 1), date(2024, 1, 3))
    assert not cal.is_trading_day(date(2024, 1, 1))
    assert cal.is_trading_day(date(2024, 1, 2))


def test_new_years_eve_is_closed_in_fixture():
    # The SET closes on Dec 29, 2023 (substitute holiday for New Year weekend)
    cal = build_calendar_from_fixture(date(2023, 12, 25), date(2023, 12, 31))
    assert not cal.is_trading_day(date(2023, 12, 29))


# ── Derived rows ──────────────────────────────────────────────────────────────

def test_derived_flag_preserved():
    d = date(2022, 3, 15)
    rec = CalendarRecord(
        calendar_date=d, is_trading_day=True, session="FULL",
        holiday_name=None, derived=True,
    )
    cal = TradingCalendar([rec])
    assert cal.is_trading_day(d)
    assert cal.to_records()[0].derived is True


# ── Module-level singleton ────────────────────────────────────────────────────

def test_get_calendar_raises_before_init():
    import mqf.market.calendar as cal_mod
    original = cal_mod._calendar
    cal_mod._calendar = None
    try:
        with pytest.raises(RuntimeError, match="not initialised"):
            get_calendar()
    finally:
        cal_mod._calendar = original


def test_init_calendar_and_module_level_wrappers():
    days = [date(2024, 1, i) for i in range(1, 5)]  # Mon–Thu
    cal = TradingCalendar([_full_day(d) for d in days])
    init_calendar(cal)

    assert is_trading_day(days[0])
    assert not is_trading_day(date(2024, 1, 6))  # Saturday (not in cal)
    assert next_trading_day(days[0]) == days[1]
    assert prev_trading_day(days[3]) == days[2]
    assert trading_days_between(days[0], days[2]) == days[:3]
    assert trading_day_offset(days[0], 2) == days[2]

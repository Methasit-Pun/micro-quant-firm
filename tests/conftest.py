"""Shared fixtures for the whole test suite."""

from __future__ import annotations

from datetime import date

import pytest

from mqf.market import costs as costs_module


@pytest.fixture(autouse=True)
def _pin_cost_staleness_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the clock `_warn_if_stale` reads so `verified_on` fixtures (mostly
    2026-01-01) don't drift into staleness warnings as real time passes — see
    `mqf.market.costs._clock`. Deliberately stale fixtures (e.g. 2020-01-01)
    stay well past the 180-day threshold regardless of the pinned date.
    """
    monkeypatch.setattr(costs_module, "_clock", lambda: date(2026, 1, 15))

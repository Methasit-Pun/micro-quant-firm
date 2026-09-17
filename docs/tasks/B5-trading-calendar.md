# B5 — Trading calendar

| | |
|---|---|
| **Version** | v0.1 |
| **Epic** | B — Data intake |
| **Size** | S (half a day) |
| **Depends on** | A2, C1 |
| **Blocks** | C2, E2, E3, every date loop |

## Objective

A definitive list of SET trading days, half sessions, and holidays, used by every component that
iterates over dates.

## Why it matters

Without it, a missing data day and a public holiday are indistinguishable. That confusion silently
corrupts rolling windows, breaks "N days ago" logic, and makes data quality checks fire on
holidays. It is a half-day task that prevents a class of bugs that is very hard to find later.

## Detailed requirements

1. Populate `dim_trading_calendar` per [DATA-MODEL.md §2.9](../DATA-MODEL.md): `calendar_date`,
   `is_trading_day`, `session` (`FULL` / `HALF` / `CLOSED`), `holiday_name`.
2. Cover the full history window plus at least 12 months forward (SET publishes the holiday
   schedule annually), so the daily runner in v2.0 knows whether tomorrow is a session.
3. Source: the SET published holiday schedule. Where history is unavailable, derive from observed
   trading days in `fact_price_eod` **and mark those rows `derived = true`** so the weaker
   provenance is visible.
4. Provide helpers used across the codebase:
   ```python
   def is_trading_day(d: date) -> bool: ...
   def next_trading_day(d: date, n: int = 1) -> date: ...
   def prev_trading_day(d: date, n: int = 1) -> date: ...
   def trading_days_between(start: date, end: date) -> list[date]: ...
   def trading_day_offset(d: date, n: int) -> date: ...
   ```
   These live in `mqf/market/calendar.py` and are the only sanctioned way to move between dates.
5. Thai specifics: Songkran (April), mid-year bank holidays, royal ceremonial days announced with
   short notice, and occasional special market closures. The calendar must be refreshable
   independently of other sources so a late-announced holiday can be added quickly.
6. A test asserts the calendar and observed price dates agree; disagreements are quality issues.

## Acceptance criteria

- [ ] `is_trading_day` is correct for a known Songkran holiday and a known half session
- [ ] `next_trading_day` across a long holiday weekend skips all closed days
- [ ] Calendar covers history start through at least 12 months ahead of today
- [ ] Derived rows are flagged and reported by `mqf data verify`
- [ ] Observed price dates and the calendar agree, or the mismatch is reported

## Tests

`tests/unit/market/test_calendar.py` with fixed dates via `freezegun`: holiday handling, offsets
across year boundaries, half-session flags, derived-row flagging.

## Traps

- Do not hardcode a holiday list in Python. It changes yearly and a stale list produces wrong
  rolling windows in a way nothing will alert on.
- Half sessions have lower volume; ADV and turnover features should be aware of `session`, so
  expose it rather than reducing the calendar to a boolean.

## Config touched

`config/market.yaml`: `calendar.source`, `calendar.forward_months`.

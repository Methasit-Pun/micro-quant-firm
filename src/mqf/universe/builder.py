"""Per-date tradeable universe construction (docs/tasks/C4-universe-builder.md).

The universe is where survivorship bias enters or is excluded, and where
liquidity realism is enforced. At 50,000 THB capital the operator cannot
trade a name whose single board lot doesn't fit the per-name weight cap
without being unable to hold it at all — so affordability is a risk control
here, not a convenience filter applied later.

Every input comes through `as_of(trade_date)` (C4 requirement 1): a name
delisted in 2019 must still appear in the universe for 2018 dates. This is
the mechanism that makes the survivorship delta in G3 measurable at all.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

import polars as pl

from mqf.data.store.reader import AsOfReader

# Precedence order: the first matching reason wins, so every excluded symbol
# gets exactly one reason code (C4 requirement 2).
REJECTION_PRECEDENCE = (
    "NOT_YET_LISTED",
    "DELISTED",
    "WRONG_BOARD",
    "NOT_INDEX_MEMBER",
    "INSUFFICIENT_HISTORY",
    "MISSING_DATA",
    "HALTED",
    "LOW_PRICE",
    "HIGH_PRICE",
    "LOW_ADV",
    "RANK_CUTOFF",
)


@dataclass(frozen=True)
class UniverseConfig:
    min_adv_thb: Decimal = Decimal("5000000")
    adv_window: int = 20
    min_price_thb: Decimal = Decimal("1.0")
    max_price_thb: Decimal | None = None
    boards: tuple[str, ...] = ("SET",)
    # Restricts the universe to point-in-time members of this named index
    # (e.g. "SET50"), via AsOfReader.index_membership (B8) -- the
    # survivorship-bias mitigation adopted for PRD open question Q2: index
    # constituent history
    # is verifiable and bounded, unlike the full set of ever-listed SET
    # stocks, which free sources do not cover completely (see
    # docs/DATA-LIMITATIONS.md §1). None means no index restriction. Set but
    # with no membership data ingested yet: every symbol is rejected
    # NOT_INDEX_MEMBER, deliberately -- an empty index membership set must
    # never be silently treated as "unconstrained".
    index_member: str | None = None
    min_listing_days: int = 250
    exclude_halted: bool = True
    max_symbols: int | None = None  # rank by ADV if set


@dataclass(frozen=True)
class UniverseResult:
    trade_date: date
    symbols: tuple[str, ...]
    rejections: dict[str, str]  # symbol -> reason code
    config_hash: str


def _config_hash(cfg: UniverseConfig) -> str:
    import hashlib
    import json

    payload = {
        "min_adv_thb": str(cfg.min_adv_thb),
        "adv_window": cfg.adv_window,
        "min_price_thb": str(cfg.min_price_thb),
        "max_price_thb": str(cfg.max_price_thb) if cfg.max_price_thb is not None else None,
        "boards": list(cfg.boards),
        "index_member": cfg.index_member,
        "min_listing_days": cfg.min_listing_days,
        "exclude_halted": cfg.exclude_halted,
        "max_symbols": cfg.max_symbols,
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _affordability_max_price(
    max_position_weight: Decimal, capital: Decimal, board_lot_size: int
) -> Decimal:
    """The highest per-share price whose single board lot still fits the per-name weight cap."""
    return (max_position_weight * capital) / board_lot_size


def build_universe(
    reader: AsOfReader,
    cfg: UniverseConfig,
    trade_date: date,
    *,
    max_position_weight: Decimal | None = None,
    capital: Decimal | None = None,
    board_lot_size: int = 100,
) -> UniverseResult:
    """The tradeable universe for `trade_date`, computed entirely from `as_of(trade_date)` data.

    `max_position_weight`/`capital` are optional: when given, they derive an
    effective affordability ceiling (a board lot must fit the per-name cap)
    that is combined with `cfg.max_price_thb` (C4 requirement 3) by taking
    the stricter of the two.
    """
    master = reader.security_master(as_of=trade_date)
    if master.height == 0:
        return UniverseResult(
            trade_date=trade_date, symbols=(), rejections={}, config_hash=_config_hash(cfg)
        )

    index_members: frozenset[str] | None = None
    if cfg.index_member is not None:
        index_members = reader.index_membership(cfg.index_member, trade_date)

    window_start = trade_date - timedelta(
        days=cfg.adv_window * 2
    )  # calendar buffer for weekends/holidays
    prices = reader.prices(None, window_start, trade_date, as_of=trade_date, adjusted=False)

    effective_max_price = cfg.max_price_thb
    if max_position_weight is not None and capital is not None:
        affordability_ceiling = _affordability_max_price(
            max_position_weight, capital, board_lot_size
        )
        effective_max_price = (
            affordability_ceiling
            if effective_max_price is None
            else min(effective_max_price, affordability_ceiling)
        )

    rejections: dict[str, str] = {}
    candidates: list[tuple[str, Decimal]] = []  # (symbol, adv) for ranking

    latest_prices = (
        prices.sort(["symbol", "trade_date"])
        .group_by("symbol")
        .agg(pl.col("trade_date").last(), pl.col("close").last(), pl.col("is_halted").last())
    )
    latest_by_symbol = {row["symbol"]: row for row in latest_prices.to_dicts()}

    adv_by_symbol: dict[str, Decimal] = {}
    if prices.height > 0:
        adv_df = (
            prices.sort(["symbol", "trade_date"])
            .group_by("symbol")
            .agg(pl.col("value_thb").tail(cfg.adv_window).mean().alias("adv"))
        )
        adv_by_symbol = {
            row["symbol"]: Decimal(str(row["adv"]))
            for row in adv_df.to_dicts()
            if row["adv"] is not None
        }

    for row in master.to_dicts():
        symbol = row["symbol"]
        reason = _reject_reason(
            row,
            trade_date,
            cfg,
            effective_max_price,
            latest_by_symbol.get(symbol),
            adv_by_symbol.get(symbol),
            index_members,
        )
        if reason is not None:
            rejections[symbol] = reason
            continue
        candidates.append((symbol, adv_by_symbol.get(symbol, Decimal("0"))))

    if cfg.max_symbols is not None and len(candidates) > cfg.max_symbols:
        candidates.sort(key=lambda item: item[1], reverse=True)
        for symbol, _adv in candidates[cfg.max_symbols :]:
            rejections[symbol] = "RANK_CUTOFF"
        candidates = candidates[: cfg.max_symbols]

    symbols = tuple(sorted(symbol for symbol, _ in candidates))
    return UniverseResult(
        trade_date=trade_date, symbols=symbols, rejections=rejections, config_hash=_config_hash(cfg)
    )


def _reject_reason(
    security_row: dict[str, object],
    trade_date: date,
    cfg: UniverseConfig,
    effective_max_price: Decimal | None,
    latest_price: dict[str, object] | None,
    adv: Decimal | None,
    index_members: frozenset[str] | None = None,
) -> str | None:
    listing_date_raw = security_row.get("listing_date")
    delisting_date_raw = security_row.get("delisting_date")
    board = security_row.get("board")
    listing_date = listing_date_raw if isinstance(listing_date_raw, date) else None
    delisting_date = delisting_date_raw if isinstance(delisting_date_raw, date) else None

    if listing_date is not None and trade_date < listing_date:
        return "NOT_YET_LISTED"
    if delisting_date is not None and trade_date > delisting_date:
        return "DELISTED"
    if board not in cfg.boards:
        return "WRONG_BOARD"
    if index_members is not None and security_row.get("symbol") not in index_members:
        return "NOT_INDEX_MEMBER"
    if listing_date is not None and (trade_date - listing_date).days < cfg.min_listing_days:
        return "INSUFFICIENT_HISTORY"
    if latest_price is None:
        return "MISSING_DATA"
    if cfg.exclude_halted and latest_price.get("is_halted"):
        return "HALTED"

    close = latest_price.get("close")
    if close is None:
        return "MISSING_DATA"
    close_dec = Decimal(str(close))
    if close_dec < cfg.min_price_thb:
        return "LOW_PRICE"
    if effective_max_price is not None and close_dec > effective_max_price:
        return "HIGH_PRICE"
    if adv is None or adv < cfg.min_adv_thb:
        return "LOW_ADV"
    return None


def build_universe_panel(
    reader: AsOfReader,
    cfg: UniverseConfig,
    start: date,
    end: date,
    *,
    max_position_weight: Decimal | None = None,
    capital: Decimal | None = None,
    board_lot_size: int = 100,
) -> pl.DataFrame:
    """`(date, symbol, in_universe, reason)` for every trading day in `[start, end]`.

    Loops `build_universe` per trading day; each call is vectorised across
    symbols internally. **Known limitation**: `DuckDBAsOfReader` opens a new
    connection per call, so a full 10-year/300-symbol panel (C4's ~2,500
    trading days) will not yet hit the "<10s" acceptance target on that
    scale — this is fine at today's data volumes but is the first thing to
    fix (a shared connection/session across the loop) if profiling shows it
    matters once Epic B ingest is populating years of real data.
    """
    trading_days = reader.trading_days(start, end)
    rows: list[dict[str, object]] = []
    for trade_date in trading_days:
        result = build_universe(
            reader,
            cfg,
            trade_date,
            max_position_weight=max_position_weight,
            capital=capital,
            board_lot_size=board_lot_size,
        )
        for symbol in result.symbols:
            rows.append({"date": trade_date, "symbol": symbol, "in_universe": True, "reason": None})
        for symbol, reason in result.rejections.items():
            rows.append(
                {"date": trade_date, "symbol": symbol, "in_universe": False, "reason": reason}
            )

    if not rows:
        return pl.DataFrame(
            schema={
                "date": pl.Date,
                "symbol": pl.Utf8,
                "in_universe": pl.Boolean,
                "reason": pl.Utf8,
            }
        )
    return pl.DataFrame(rows)

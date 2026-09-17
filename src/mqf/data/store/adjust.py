"""Query-time price adjustment for splits and dividends (docs/DATA-MODEL.md §2.3).

The adjustment factor for a price at date `t` is the product of ratios for
every corporate action with `ex_date > t` that has both **executed** and
been **knowable** by `as_of`: `ex_date <= as_of` and `knowledge_date <= as_of`.

This is a deliberate refinement of DATA-MODEL.md's literal formula (which
gates only on `knowledge_date <= as_of`). A merely-*announced* split must not
retroactively rewrite history before it executes: on 2020-03-15 (announced
2020-03-01, ex 2020-04-01), no real data vendor has adjusted anything yet —
the shares have not split. Gating on `ex_date <= as_of` alone would almost
always suffice (announce always precedes ex), but keeping `knowledge_date
<= as_of` too protects against a backfilled/late-discovered action where the
system's own knowledge of the action lags its real-world execution — exactly
the scenario `knowledge_date` exists to model. A backtest standing before a
split's announcement sees unsplit prices, and so does one standing after the
announcement but before execution — both correct, and the second is the
subtle case most libraries get wrong.

Split / reverse-split / stock-dividend adjustment is structural and always
applied. Cash-dividend adjustment is a modelling choice (price-return vs
total-return backtest) and is gated by `include_dividends`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

import duckdb
import polars as pl

from mqf.logging import get_logger

logger = get_logger(__name__)

ADJUSTMENT_FACTORS_SCHEMA: dict[str, type[pl.DataType]] = {
    "symbol": pl.Utf8,
    "effective_from": pl.Date,
    "factor": pl.Float64,
}


def _empty_events() -> pl.DataFrame:
    return pl.DataFrame(schema=ADJUSTMENT_FACTORS_SCHEMA)


def _share_ratio_events(
    conn: duckdb.DuckDBPyConnection, symbols: Sequence[str], as_of: date
) -> pl.DataFrame:
    placeholders = ", ".join("?" for _ in symbols)
    rows = conn.execute(
        f"""
        SELECT symbol, ex_date, ratio_from, ratio_to
        FROM fact_corporate_action
        WHERE symbol IN ({placeholders})
          AND knowledge_date <= ?
          AND ex_date <= ?
          AND action_type IN ('SPLIT', 'REVERSE_SPLIT', 'STOCK_DIV')
        """,  # noqa: S608 - placeholders are parameterized, not interpolated
        [*symbols, as_of, as_of],
    ).fetchall()

    symbols_out: list[str] = []
    dates_out: list[date] = []
    factors_out: list[float] = []
    for symbol, ex_date, ratio_from, ratio_to in rows:
        if not ratio_from or not ratio_to or ratio_to == 0:
            logger.warning("skipping_malformed_split_ratio", symbol=symbol, ex_date=str(ex_date))
            continue
        symbols_out.append(symbol)
        dates_out.append(ex_date)
        factors_out.append(float(Decimal(str(ratio_from)) / Decimal(str(ratio_to))))

    if not symbols_out:
        return _empty_events()
    return pl.DataFrame(
        {"symbol": symbols_out, "effective_from": dates_out, "factor": factors_out},
        schema=ADJUSTMENT_FACTORS_SCHEMA,
    )


def _cash_dividend_events(
    conn: duckdb.DuckDBPyConnection, symbols: Sequence[str], as_of: date
) -> pl.DataFrame:
    placeholders = ", ".join("?" for _ in symbols)
    rows = conn.execute(
        f"""
        SELECT ca.symbol, ca.ex_date, ca.value, px.prev_close
        FROM fact_corporate_action ca
        LEFT JOIN fact_price_eod px
          ON px.symbol = ca.symbol AND px.trade_date = ca.ex_date
        WHERE ca.symbol IN ({placeholders})
          AND ca.knowledge_date <= ?
          AND ca.ex_date <= ?
          AND ca.action_type = 'CASH_DIV'
        """,  # noqa: S608
        [*symbols, as_of, as_of],
    ).fetchall()

    symbols_out: list[str] = []
    dates_out: list[date] = []
    factors_out: list[float] = []
    for symbol, ex_date, value, prev_close in rows:
        if value is None or prev_close is None or prev_close <= 0:
            logger.warning(
                "skipping_dividend_adjustment_missing_reference_price",
                symbol=symbol,
                ex_date=str(ex_date),
            )
            continue
        symbols_out.append(symbol)
        dates_out.append(ex_date)
        factors_out.append(float(1 - (Decimal(str(value)) / Decimal(str(prev_close)))))

    if not symbols_out:
        return _empty_events()
    return pl.DataFrame(
        {"symbol": symbols_out, "effective_from": dates_out, "factor": factors_out},
        schema=ADJUSTMENT_FACTORS_SCHEMA,
    )


def _log_unhandled_actions(
    conn: duckdb.DuckDBPyConnection, symbols: Sequence[str], as_of: date
) -> None:
    """RIGHTS and PAR_CHANGE get no adjustment yet — logged, not silently dropped (C2 trap)."""
    placeholders = ", ".join("?" for _ in symbols)
    rows = conn.execute(
        f"""
        SELECT symbol, action_type, ex_date FROM fact_corporate_action
        WHERE symbol IN ({placeholders}) AND knowledge_date <= ?
          AND action_type IN ('RIGHTS', 'PAR_CHANGE')
        """,  # noqa: S608
        [*symbols, as_of],
    ).fetchall()
    for symbol, action_type, ex_date in rows:
        logger.warning(
            "unhandled_corporate_action_no_adjustment_applied",
            symbol=symbol,
            action_type=action_type,
            ex_date=str(ex_date),
        )


def adjustment_factors(
    conn: duckdb.DuckDBPyConnection,
    symbols: Sequence[str],
    as_of: date,
    *,
    include_dividends: bool = True,
) -> pl.DataFrame:
    """One row per `(symbol, effective_from)` with the cumulative factor.

    For a price at `trade_date < effective_from`, the applicable cumulative
    factor is the row with the smallest `effective_from` strictly greater
    than `trade_date` — which already equals the product of that action and
    every later one, by the suffix-product construction below. A
    `trade_date` at or after every known `effective_from` gets factor `1.0`.
    """
    if not symbols:
        return _empty_events()

    _log_unhandled_actions(conn, symbols, as_of)

    parts = [_share_ratio_events(conn, symbols, as_of)]
    if include_dividends:
        parts.append(_cash_dividend_events(conn, symbols, as_of))
    non_empty = [p for p in parts if p.height > 0]
    if not non_empty:
        return _empty_events()

    events = pl.concat(non_empty, how="vertical")

    # Multiple actions can share an ex_date; combine them into one ratio first.
    combined = events.group_by(["symbol", "effective_from"]).agg(pl.col("factor").product())

    # Suffix cumulative product per symbol: latest ex_date carries just its
    # own ratio, each earlier ex_date carries its ratio times everything after it.
    result = combined.with_columns(
        pl.col("factor")
        .cum_prod()
        .over("symbol", order_by="effective_from", descending=True)
        .alias("factor")
    ).sort(["symbol", "effective_from"])
    return result


def factor_at(factors: pl.DataFrame, symbol: str, trade_date: date) -> float:
    """The cumulative adjustment factor applicable to `symbol` at `trade_date`.

    Convenience for callers outside the vectorised `apply_adjustment` path
    (e.g. golden tests asserting a single hand-computed value).
    """
    subset = factors.filter((pl.col("symbol") == symbol) & (pl.col("effective_from") > trade_date))
    if subset.height == 0:
        return 1.0
    return float(subset.sort("effective_from").row(0, named=True)["factor"])


def apply_adjustment(
    prices: pl.DataFrame,
    factors: pl.DataFrame,
    price_columns: Sequence[str],
    volume_column: str | None,
) -> pl.DataFrame:
    """Apply `factors` to `prices` (must have `symbol`, `trade_date`), vectorised via an asof join.

    Volume is adjusted **inversely** to price (DATA-MODEL §2.3 / C2 requirement 3).
    """
    if factors.height == 0 or prices.height == 0:
        return prices

    prices_sorted = prices.sort(["symbol", "trade_date"])
    factors_sorted = factors.sort(["symbol", "effective_from"])

    # We need the factor row with the smallest effective_from STRICTLY greater
    # than trade_date. polars' forward asof join matches effective_from >=
    # trade_date (inclusive), so shift the join key forward by one day to
    # make it exclusive.
    joined = (
        prices_sorted.with_columns((pl.col("trade_date") + pl.duration(days=1)).alias("_join_key"))
        .join_asof(
            factors_sorted,
            left_on="_join_key",
            right_on="effective_from",
            by="symbol",
            strategy="forward",
        )
        .with_columns(pl.col("factor").fill_null(1.0))
        .drop("_join_key", "effective_from")
    )

    for col in price_columns:
        if col in joined.columns:
            joined = joined.with_columns((pl.col(col) * pl.col("factor")).alias(col))
    if volume_column is not None and volume_column in joined.columns:
        joined = joined.with_columns(
            (pl.col(volume_column) / pl.col("factor")).round(0).cast(pl.Int64).alias(volume_column)
        )
    return joined.drop("factor")

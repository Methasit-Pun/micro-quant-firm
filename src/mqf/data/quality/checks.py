"""The 14 data quality checks (docs/tasks/C3-data-quality-checks.md).

Each check is a small class with `id`, `severity`, `description`, and
`run(conn) -> list[Issue]`. Adding a check means adding a class and listing
it in `build_checks` — the runner never needs to change.

**Never auto-repair.** A check that silently fixes data destroys the
evidence that the source is unreliable — report, waive deliberately
(`config/quality_waivers.yaml`), or fix the ingest.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Protocol

import duckdb

from mqf.config.schema import AppConfig

# Documented primary keys (docs/DATA-MODEL.md §2), used by Q-004's duplicate
# scan. DuckDB enforces PRIMARY KEY on plain INSERT as of the version this
# project targets, but not across every load path (e.g. bulk COPY), so this
# check is defense-in-depth rather than redundant.
TABLE_PRIMARY_KEYS: dict[str, tuple[str, ...]] = {
    "dim_security": ("symbol", "knowledge_date"),
    "dim_trading_calendar": ("calendar_date",),
    "fact_price_eod": ("symbol", "trade_date", "source"),
    "fact_corporate_action": ("symbol", "action_type", "ex_date"),
    "fact_investor_flow": ("trade_date", "investor_type", "market"),
    "fact_fundamental": ("symbol", "period_end", "period_type", "metric", "restatement_seq"),
    "fact_announcement": ("announcement_id",),
    "fact_index_membership": ("index_name", "symbol", "effective_from"),
}

Severity = str  # "error" | "warning"


@dataclass(frozen=True)
class Issue:
    """One finding from one check."""

    check_id: str
    severity: Severity
    table: str | None
    symbol: str | None
    trade_date: date | None
    detail: str


class QualityCheck(Protocol):
    id: str
    severity: Severity
    description: str

    def run(self, conn: duckdb.DuckDBPyConnection) -> list[Issue]: ...


def _existing_tables(conn: duckdb.DuckDBPyConnection) -> set[str]:
    rows = conn.execute("SELECT table_name FROM information_schema.tables").fetchall()
    return {r[0] for r in rows}


class Q001PriceGaps:
    id = "Q-001"
    severity = "error"
    description = "A trading day with no price row for a listed, unsuspended symbol."

    def run(self, conn: duckdb.DuckDBPyConnection) -> list[Issue]:
        # `today` comes from Python, never DuckDB's CURRENT_DATE: on this
        # machine's locale, CURRENT_DATE/CURRENT_TIMESTAMP resolve to garbage
        # (observed: a Thai Buddhist-calendar year misread as a proleptic
        # Gregorian BC date), which silently makes every date comparison wrong.
        today = date.today()
        rows = conn.execute(
            """
            WITH listed AS (
                SELECT symbol, listing_date, delisting_date
                FROM dim_security
                QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY knowledge_date DESC) = 1
            ),
            expected AS (
                SELECT l.symbol, c.calendar_date
                FROM listed l
                JOIN dim_trading_calendar c
                  ON c.is_trading_day
                 AND c.calendar_date >= COALESCE(l.listing_date, c.calendar_date)
                 AND c.calendar_date <= COALESCE(l.delisting_date, ?)
            )
            SELECT e.symbol, e.calendar_date
            FROM expected e
            LEFT JOIN fact_price_eod p ON p.symbol = e.symbol AND p.trade_date = e.calendar_date
            WHERE p.symbol IS NULL
            ORDER BY e.symbol, e.calendar_date
            """,
            [today],
        ).fetchall()
        return [
            Issue(self.id, self.severity, "fact_price_eod", symbol, trade_date, "missing price row")
            for symbol, trade_date in rows
        ]


class Q002OhlcSanity:
    id = "Q-002"
    severity = "error"
    description = "Zero/negative price, high < low, or close outside [low, high]."

    def run(self, conn: duckdb.DuckDBPyConnection) -> list[Issue]:
        rows = conn.execute(
            """
            SELECT symbol, trade_date, open, high, low, close
            FROM fact_price_eod
            WHERE open <= 0 OR high <= 0 OR low <= 0 OR close <= 0
               OR high < low OR close > high OR close < low
            """
        ).fetchall()
        return [
            Issue(
                self.id,
                self.severity,
                "fact_price_eod",
                symbol,
                trade_date,
                f"OHLC sanity failed: open={o} high={h} low={low} close={c}",
            )
            for symbol, trade_date, o, h, low, c in rows
        ]


class Q003ExtremeMove:
    id = "Q-003"
    severity = "warning"
    description = "Single-day move beyond the price band without a corporate action or halt."

    def __init__(self, price_band_pct: float) -> None:
        self._threshold = price_band_pct

    def run(self, conn: duckdb.DuckDBPyConnection) -> list[Issue]:
        rows = conn.execute(
            """
            SELECT p.symbol, p.trade_date, p.prev_close, p.close
            FROM fact_price_eod p
            WHERE p.prev_close > 0
              AND NOT p.is_halted
              AND abs(p.close / p.prev_close - 1) > ?
              AND NOT EXISTS (
                  SELECT 1 FROM fact_corporate_action ca
                  WHERE ca.symbol = p.symbol AND ca.ex_date = p.trade_date
              )
            """,
            [self._threshold],
        ).fetchall()
        return [
            Issue(
                self.id,
                self.severity,
                "fact_price_eod",
                symbol,
                trade_date,
                f"move {float(close) / float(prev_close) - 1:.2%} beyond band, no corp action/halt",
            )
            for symbol, trade_date, prev_close, close in rows
        ]


class Q004DuplicateKeys:
    id = "Q-004"
    severity = "error"
    description = "Duplicate primary keys in any table."

    def run(self, conn: duckdb.DuckDBPyConnection) -> list[Issue]:
        existing = _existing_tables(conn)
        issues: list[Issue] = []
        for table, pk_columns in TABLE_PRIMARY_KEYS.items():
            if table not in existing:
                continue
            cols = ", ".join(pk_columns)
            dup_rows = conn.execute(
                f"SELECT {cols}, count(*) FROM {table} GROUP BY {cols} HAVING count(*) > 1"  # noqa: S608
            ).fetchall()
            for row in dup_rows:
                key = dict(zip(pk_columns, row[:-1], strict=True))
                detail = f"duplicate key {key} (x{row[-1]})"
                issues.append(Issue(self.id, self.severity, table, None, None, detail))
        return issues


class Q005PricesAfterDelisting:
    id = "Q-005"
    severity = "error"
    description = "Prices recorded after a symbol's delisting_date."

    def run(self, conn: duckdb.DuckDBPyConnection) -> list[Issue]:
        rows = conn.execute(
            """
            WITH latest AS (
                SELECT symbol, delisting_date
                FROM dim_security
                WHERE delisting_date IS NOT NULL
                QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY knowledge_date DESC) = 1
            )
            SELECT p.symbol, p.trade_date
            FROM fact_price_eod p
            JOIN latest d ON d.symbol = p.symbol
            WHERE p.trade_date > d.delisting_date
            """
        ).fetchall()
        return [
            Issue(
                self.id,
                self.severity,
                "fact_price_eod",
                symbol,
                trade_date,
                "price after delisting_date",
            )
            for symbol, trade_date in rows
        ]


class Q006SymbolMissingFromMaster:
    id = "Q-006"
    severity = "error"
    description = "A symbol appears in prices but not in dim_security."

    def run(self, conn: duckdb.DuckDBPyConnection) -> list[Issue]:
        rows = conn.execute(
            """
            SELECT DISTINCT p.symbol
            FROM fact_price_eod p
            LEFT JOIN dim_security d ON d.symbol = p.symbol
            WHERE d.symbol IS NULL
            """
        ).fetchall()
        return [
            Issue(
                self.id, self.severity, "fact_price_eod", symbol, None, "missing from dim_security"
            )
            for (symbol,) in rows
        ]


class Q007FlowReconciliation:
    id = "Q-007"
    severity = "error"
    description = "Investor-flow buy/sell totals don't reconcile across investor types."

    def __init__(self, tolerance_bps: float) -> None:
        self._tolerance = tolerance_bps / 10_000

    def run(self, conn: duckdb.DuckDBPyConnection) -> list[Issue]:
        rows = conn.execute(
            """
            SELECT trade_date, market, sum(buy_value_thb), sum(sell_value_thb)
            FROM fact_investor_flow
            GROUP BY trade_date, market
            """
        ).fetchall()
        issues = []
        for trade_date, market, total_buy, total_sell in rows:
            total_buy = float(total_buy)
            total_sell = float(total_sell)
            if total_buy == 0:
                continue
            if abs(total_buy - total_sell) / total_buy > self._tolerance:
                issues.append(
                    Issue(
                        self.id,
                        self.severity,
                        "fact_investor_flow",
                        None,
                        trade_date,
                        f"{market}: buy={total_buy:.2f} sell={total_sell:.2f} do not reconcile",
                    )
                )
        return issues


class Q008EstimatedKnowledgeDates:
    id = "Q-008"
    severity = "warning"
    description = "Rows with knowledge_date_estimated=true, counted by table."

    def run(self, conn: duckdb.DuckDBPyConnection) -> list[Issue]:
        existing = _existing_tables(conn)
        issues = []
        for table in ("fact_fundamental", "fact_corporate_action"):
            if table not in existing:
                continue
            row = conn.execute(
                f"SELECT count(*) FROM {table} WHERE knowledge_date_estimated"  # noqa: S608
            ).fetchone()
            count = row[0] if row else 0
            if count > 0:
                issues.append(
                    Issue(
                        self.id,
                        self.severity,
                        table,
                        None,
                        None,
                        f"{count} rows with estimated knowledge_date",
                    )
                )
        return issues


class Q009StaleSymbol:
    id = "Q-009"
    severity = "warning"
    description = "No price rows for N trading days while still listed."

    def __init__(self, stale_symbol_days: int) -> None:
        self._n = stale_symbol_days

    def run(self, conn: duckdb.DuckDBPyConnection) -> list[Issue]:
        # today from Python, not DuckDB's CURRENT_DATE — see Q001PriceGaps.
        today = date.today()
        rows = conn.execute(
            """
            WITH listed AS (
                SELECT symbol FROM dim_security WHERE delisting_date IS NULL
                QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY knowledge_date DESC) = 1
            ),
            last_seen AS (
                SELECT symbol, max(trade_date) AS last_trade_date
                FROM fact_price_eod GROUP BY symbol
            )
            SELECT l.symbol, s.last_trade_date
            FROM listed l
            JOIN last_seen s ON s.symbol = l.symbol
            WHERE s.last_trade_date < ? - INTERVAL (?) DAY
            """,
            [today, self._n * 2],
        ).fetchall()
        return [
            Issue(
                self.id,
                self.severity,
                "fact_price_eod",
                symbol,
                last_trade_date,
                f"no price rows since {last_trade_date}",
            )
            for symbol, last_trade_date in rows
        ]


class Q010CrossSourceDisagreement:
    id = "Q-010"
    severity = "warning"
    description = "Cross-source price disagreement beyond tolerance (only if >1 source present)."

    def __init__(self, tolerance_bps: float) -> None:
        self._tolerance = tolerance_bps / 10_000

    def run(self, conn: duckdb.DuckDBPyConnection) -> list[Issue]:
        rows = conn.execute(
            """
            SELECT symbol, trade_date, min(close), max(close), count(DISTINCT source)
            FROM fact_price_eod
            GROUP BY symbol, trade_date
            HAVING count(DISTINCT source) > 1
            """
        ).fetchall()
        issues = []
        for symbol, trade_date, lo, hi, _n in rows:
            lo, hi = float(lo), float(hi)
            if lo <= 0:
                continue
            if (hi - lo) / lo > self._tolerance:
                issues.append(
                    Issue(
                        self.id,
                        self.severity,
                        "fact_price_eod",
                        symbol,
                        trade_date,
                        f"close disagreement across sources: {lo} vs {hi}",
                    )
                )
        return issues


class Q011CalendarDisagreement:
    id = "Q-011"
    severity = "warning"
    description = (
        "A trade date with price data that the trading calendar marks as not a trading day."
    )

    def run(self, conn: duckdb.DuckDBPyConnection) -> list[Issue]:
        rows = conn.execute(
            """
            SELECT DISTINCT p.trade_date
            FROM fact_price_eod p
            LEFT JOIN dim_trading_calendar c ON c.calendar_date = p.trade_date
            WHERE c.calendar_date IS NULL OR NOT c.is_trading_day
            ORDER BY p.trade_date
            """
        ).fetchall()
        return [
            Issue(
                self.id,
                self.severity,
                "fact_price_eod",
                None,
                trade_date,
                "prices exist but calendar disagrees",
            )
            for (trade_date,) in rows
        ]


class Q012DelistedCoverage:
    id = "Q-012"
    severity = "warning"
    description = "Delisted-name coverage below the standing survivorship expectation."

    # A heuristic floor, not a config knob: real SET history has meaningful
    # delisting activity, so near-zero coverage is a standing red flag that
    # the free/scraped universe is survivorship-biased (PRD constraint C8).
    _MIN_DELISTED_FRACTION = 0.03

    def run(self, conn: duckdb.DuckDBPyConnection) -> list[Issue]:
        row = conn.execute(
            """
            SELECT
                count(DISTINCT symbol) FILTER (WHERE delisting_date IS NOT NULL),
                count(DISTINCT symbol)
            FROM dim_security
            """
        ).fetchone()
        if row is None:
            return []
        delisted, total = row
        if total == 0:
            return []
        fraction = delisted / total
        if fraction < self._MIN_DELISTED_FRACTION:
            return [
                Issue(
                    self.id,
                    self.severity,
                    "dim_security",
                    None,
                    None,
                    f"only {fraction:.1%} of {total} symbols are marked delisted "
                    f"(expected >= {self._MIN_DELISTED_FRACTION:.0%}); likely survivorship bias",
                )
            ]
        return []


class Q013CorporateActionNoPriceMovement:
    id = "Q-013"
    severity = "warning"
    description = "A split/stock-dividend with no corresponding ex-date price movement."

    _TOLERANCE = 0.5  # loose sanity net, not a precise reconciliation

    def run(self, conn: duckdb.DuckDBPyConnection) -> list[Issue]:
        rows = conn.execute(
            """
            SELECT ca.symbol, ca.ex_date, ca.ratio_from, ca.ratio_to,
                   px.close, prior.close AS prior_close
            FROM fact_corporate_action ca
            LEFT JOIN fact_price_eod px ON px.symbol = ca.symbol AND px.trade_date = ca.ex_date
            LEFT JOIN fact_price_eod prior
                   ON prior.symbol = ca.symbol
                  AND prior.trade_date = (
                        SELECT max(trade_date) FROM fact_price_eod
                        WHERE symbol = ca.symbol AND trade_date < ca.ex_date
                  )
            WHERE ca.action_type IN ('SPLIT', 'REVERSE_SPLIT', 'STOCK_DIV')
              AND ca.ratio_from IS NOT NULL AND ca.ratio_to IS NOT NULL AND ca.ratio_to != 0
            """
        ).fetchall()
        issues = []
        for symbol, ex_date, ratio_from, ratio_to, close, prior_close in rows:
            if close is None or prior_close is None or prior_close == 0:
                issues.append(
                    Issue(
                        self.id,
                        self.severity,
                        "fact_corporate_action",
                        symbol,
                        ex_date,
                        "no price data around ex_date",
                    )
                )
                continue
            expected_ratio = float(ratio_from) / float(ratio_to)
            observed_ratio = float(close) / float(prior_close)
            if (
                expected_ratio == 0
                or abs(observed_ratio - expected_ratio) / expected_ratio > self._TOLERANCE
            ):
                issues.append(
                    Issue(
                        self.id,
                        self.severity,
                        "fact_corporate_action",
                        symbol,
                        ex_date,
                        f"expected ratio {expected_ratio:.4f}, observed {observed_ratio:.4f}",
                    )
                )
        return issues


class Q014ZeroVolumeNotHalted:
    id = "Q-014"
    severity = "warning"
    description = "Zero volume on a non-halted trading day."

    def run(self, conn: duckdb.DuckDBPyConnection) -> list[Issue]:
        rows = conn.execute(
            "SELECT symbol, trade_date FROM fact_price_eod WHERE volume = 0 AND NOT is_halted"
        ).fetchall()
        return [
            Issue(
                self.id,
                self.severity,
                "fact_price_eod",
                symbol,
                trade_date,
                "zero volume, not flagged halted",
            )
            for symbol, trade_date in rows
        ]


def build_checks(cfg: AppConfig) -> list[QualityCheck]:
    """Instantiate every check, wired with its config-derived thresholds."""
    return [
        Q001PriceGaps(),
        Q002OhlcSanity(),
        Q003ExtremeMove(float(cfg.market.price_band_pct)),
        Q004DuplicateKeys(),
        Q005PricesAfterDelisting(),
        Q006SymbolMissingFromMaster(),
        Q007FlowReconciliation(float(cfg.quality.crosscheck_tolerance_bps)),
        Q008EstimatedKnowledgeDates(),
        Q009StaleSymbol(cfg.quality.stale_symbol_days),
        Q010CrossSourceDisagreement(float(cfg.quality.crosscheck_tolerance_bps)),
        Q011CalendarDisagreement(),
        Q012DelistedCoverage(),
        Q013CorporateActionNoPriceMovement(),
        Q014ZeroVolumeNotHalted(),
    ]

"""CSV-based investor flow adapter for SET data (B4).

The SET publishes daily investor-type buy/sell statistics. This adapter
reads those CSVs from ``data/raw/csv_import/investor_flow/`` and returns
a normalised :class:`RawPayload`.

Expected CSV format (flexible — two layouts are supported):

**Wide format** (one row per date, one column pair per investor type):
    date, foreign_buy, foreign_sell, institution_buy, institution_sell,
    prop_buy, prop_sell, retail_buy, retail_sell

**Long format** (one row per date × investor type):
    date, investor_type, buy_value, sell_value[, market]

Column names are normalised (lower-cased, spaces → underscores) before
checking. Values must be in THB (not millions) — if the source uses
millions, set ``value_unit="million"`` to trigger a ×1,000,000
multiplication.

The ``market`` field defaults to ``"SET"``; use the ``market`` kwarg to
override when loading MAI data.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

from mqf.data.sources.base import RawPayload
from mqf.logging import get_logger

logger = get_logger(__name__)

_SOURCE_ID = "csv_import"
_DATASET = "investor_flow"

# SET investor type canonical labels
_INVESTOR_TYPE_MAP = {
    # Wide-format column prefixes → canonical type
    "foreign": "FOREIGN",
    "institution": "INSTITUTION",
    "prop": "PROP",
    "retail": "RETAIL",
    # Alternative spellings the operator might use
    "inst": "INSTITUTION",
    "local_institution": "INSTITUTION",
    "local_inst": "INSTITUTION",
    "proprietary": "PROP",
    "dealer": "PROP",
}


class CSVFlowAdapter:
    """Reads SET investor flow CSVs and returns a normalised :class:`RawPayload`.

    Args:
        value_unit: ``"thb"`` (default) or ``"million"`` — multiply by 1e6 if
            the source file reports in millions of THB.
        market: market label to attach to all rows (default ``"SET"``).
    """

    source_id = _SOURCE_ID

    def __init__(self, value_unit: str = "thb", market: str = "SET") -> None:
        self._multiplier = 1_000_000.0 if value_unit.lower() == "million" else 1.0
        self._market = market

    def fetch(self, start: date, end: date, csv_path: Path | None = None) -> RawPayload:
        """Read a flow CSV and return a normalised payload filtered to ``[start, end]``.

        Uses ``csv_path`` if given, otherwise the newest CSV in the default directory.
        """
        path = csv_path or _find_latest_csv()
        if path is None:
            logger.warning(
                "flow_csv_not_found",
                hint=(
                    "Place a SET investor-flow CSV in "
                    "data/raw/csv_import/investor_flow/"
                ),
            )
            return RawPayload(
                source_id=_SOURCE_ID,
                dataset=_DATASET,
                fetch_date=date.today(),
                frame=_empty_flow_frame(),
                metadata={"path": None},
            )

        raw = pl.read_csv(path, infer_schema_length=500)
        normalised = _normalise_columns(raw)

        if _is_wide_format(normalised):
            long = _wide_to_long(normalised, self._market)
        else:
            long = _normalise_long(normalised, self._market)

        if self._multiplier != 1.0:
            long = long.with_columns(
                [
                    (pl.col("buy_value_thb") * self._multiplier).alias("buy_value_thb"),
                    (pl.col("sell_value_thb") * self._multiplier).alias("sell_value_thb"),
                    (pl.col("net_value_thb") * self._multiplier).alias("net_value_thb"),
                ]
            )

        long = long.filter(
            (pl.col("trade_date") >= pl.lit(start)) & (pl.col("trade_date") <= pl.lit(end))
        )

        return RawPayload(
            source_id=_SOURCE_ID,
            dataset=_DATASET,
            fetch_date=date.today(),
            frame=long,
            metadata={"path": str(path), "start": str(start), "end": str(end)},
        )


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _find_latest_csv(
    search_dir: Path | None = None,
) -> Path | None:
    """Return the newest CSV in the default investor flow directory."""
    if search_dir is None:
        search_dir = Path("data/raw/csv_import/investor_flow")
    if not search_dir.exists():
        return None
    csvs = sorted(search_dir.rglob("*.csv"))
    return csvs[-1] if csvs else None


def _normalise_columns(df: pl.DataFrame) -> pl.DataFrame:
    rename = {c: c.strip().lower().replace(" ", "_").replace("-", "_") for c in df.columns}
    return df.rename(rename)


def _is_wide_format(df: pl.DataFrame) -> bool:
    """Detect wide format: has a 'date' column + at least one '*_buy*' column."""
    cols = set(df.columns)
    date_col = "date" in cols or "trade_date" in cols
    has_buy = any("buy" in c for c in cols)
    has_sell = any("sell" in c for c in cols)
    return date_col and has_buy and has_sell and "investor_type" not in cols


def _wide_to_long(df: pl.DataFrame, market: str) -> pl.DataFrame:
    """Convert wide (one column-pair per investor type) to long format."""
    date_col = "trade_date" if "trade_date" in df.columns else "date"
    df = df.with_columns(pl.col(date_col).str.to_date(strict=False).alias("trade_date"))

    rows: list[dict[str, Any]] = []
    for row in df.iter_rows(named=True):
        td = row["trade_date"]
        if td is None:
            continue
        for prefix, canonical in _INVESTOR_TYPE_MAP.items():
            buy_col = f"{prefix}_buy"
            sell_col = f"{prefix}_sell"
            if buy_col not in row or sell_col not in row:
                # try value_thb suffix variants
                buy_col = f"{prefix}_buy_value"
                sell_col = f"{prefix}_sell_value"
                if buy_col not in row or sell_col not in row:
                    continue
            buy_val = _to_float(row.get(buy_col))
            sell_val = _to_float(row.get(sell_col))
            if buy_val is None and sell_val is None:
                continue
            buy_val = buy_val or 0.0
            sell_val = sell_val or 0.0
            src_label = f"{prefix}_buy/{prefix}_sell"
            rows.append(
                {
                    "trade_date": td,
                    "investor_type": canonical,
                    "buy_value_thb": buy_val,
                    "sell_value_thb": sell_val,
                    "net_value_thb": buy_val - sell_val,
                    "market": market,
                    "source_label": src_label,
                }
            )

    if not rows:
        return _empty_flow_frame()
    return pl.DataFrame(rows, schema=_flow_schema())


def _normalise_long(df: pl.DataFrame, market: str) -> pl.DataFrame:
    """Normalise a long-format CSV to the canonical schema."""
    date_col = "trade_date" if "trade_date" in df.columns else "date"
    df = df.with_columns(pl.col(date_col).str.to_date(strict=False).alias("trade_date"))

    # Map investor_type labels to canonical names
    if "investor_type" in df.columns:
        df = df.with_columns(
            pl.col("investor_type")
            .map_elements(
                lambda x: _INVESTOR_TYPE_MAP.get(str(x).lower().replace(" ", "_"), str(x)),
                return_dtype=pl.Utf8,
            )
            .alias("investor_type")
        )

    # Normalise buy/sell column names
    col_renames: dict[str, str] = {}
    for c in df.columns:
        if c in ("buy_value", "buy_val", "buy"):
            col_renames[c] = "buy_value_thb"
        elif c in ("sell_value", "sell_val", "sell"):
            col_renames[c] = "sell_value_thb"
        elif c in ("net_value", "net_val", "net"):
            col_renames[c] = "net_value_thb"
    if col_renames:
        df = df.rename(col_renames)

    for col in ("buy_value_thb", "sell_value_thb"):
        if col not in df.columns:
            df = df.with_columns(pl.lit(0.0).alias(col))
        else:
            df = df.with_columns(pl.col(col).cast(pl.Float64, strict=False).fill_null(0.0))

    if "net_value_thb" not in df.columns:
        df = df.with_columns(
            (pl.col("buy_value_thb") - pl.col("sell_value_thb")).alias("net_value_thb")
        )
    else:
        df = df.with_columns(pl.col("net_value_thb").cast(pl.Float64, strict=False))

    if "market" not in df.columns:
        df = df.with_columns(pl.lit(market).alias("market"))

    if "source_label" not in df.columns:
        df = df.with_columns(pl.lit(None).cast(pl.Utf8).alias("source_label"))

    keep = ["trade_date", "investor_type", "buy_value_thb", "sell_value_thb",
            "net_value_thb", "market", "source_label"]
    present = [c for c in keep if c in df.columns]
    return df.select(present)


def _to_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        return float(str(val).replace(",", ""))
    except (ValueError, TypeError):
        return None


def _flow_schema() -> dict[str, Any]:
    return {
        "trade_date": pl.Date,
        "investor_type": pl.Utf8,
        "buy_value_thb": pl.Float64,
        "sell_value_thb": pl.Float64,
        "net_value_thb": pl.Float64,
        "market": pl.Utf8,
        "source_label": pl.Utf8,
    }


def _empty_flow_frame() -> pl.DataFrame:
    return pl.DataFrame(schema=_flow_schema())

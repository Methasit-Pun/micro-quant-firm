"""Source adapter protocols and shared data types (B1–B5).

Source adapters own exactly one responsibility: fetch raw data from an external
system and return it as a :class:`RawPayload`. They must not write to the store;
that belongs to ``data/ingest/``. They must not interpret business meaning beyond
what is needed to produce the raw frame (e.g. column renaming is fine,
computing adjustment factors is not).

Each adapter documents its data source's terms of use and rate limits in its
module docstring (NFR8).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Protocol

import polars as pl


@dataclass
class RawPayload:
    """One fetch's raw data before any transformation.

    Written to the Parquet lake verbatim (B1 requirement 1). The ``frame``
    schema is source-specific; the ingest layer normalises it.
    """

    source_id: str
    dataset: str
    fetch_date: date
    frame: pl.DataFrame
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class IngestResult:
    """Summary of one completed ingest run, suitable for logging and the CLI."""

    run_id: str
    source_id: str
    dataset: str
    rows_written: int
    symbols_fetched: list[str]
    symbols_empty: list[str]
    date_start: date | None
    date_end: date | None
    dry_run: bool = False


class PriceSource(Protocol):
    """Fetches raw EOD OHLCV data for a set of symbols (B1)."""

    source_id: str

    def fetch(
        self,
        symbols: Sequence[str] | None,
        start: date,
        end: date,
    ) -> RawPayload: ...


class SecurityMasterSource(Protocol):
    """Fetches security master rows (B2)."""

    source_id: str

    def fetch_listed(self) -> RawPayload: ...

    def fetch_delisted(self) -> RawPayload: ...


class CorporateActionSource(Protocol):
    """Fetches corporate action events (B3)."""

    source_id: str

    def fetch(
        self,
        symbols: Sequence[str] | None,
        start: date,
        end: date,
    ) -> RawPayload: ...


class FlowSource(Protocol):
    """Fetches daily investor-type flow data (B4)."""

    source_id: str

    def fetch(self, start: date, end: date) -> RawPayload: ...


class CalendarSource(Protocol):
    """Fetches or derives trading calendar records (B5)."""

    source_id: str

    def fetch(self, start: date, end: date) -> RawPayload: ...

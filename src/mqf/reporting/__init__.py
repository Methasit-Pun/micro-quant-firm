"""Reporting package: metrics, run comparison, tearsheet scaffolding."""

from mqf.reporting.compare import (
    RunDiff,
    RunSummary,
    compare_many,
    compare_runs,
    render_json,
    render_markdown,
    render_multi_run_table,
    render_terminal,
)
from mqf.reporting.metrics import (
    MetricsConfig,
    PerformanceMetrics,
    compute_metrics,
)
from mqf.reporting.tearsheet import (
    RunBundle,
    TearsheetError,
    TearsheetResult,
    load_run_bundle,
    render_tearsheet,
)

__all__ = [
    "MetricsConfig",
    "PerformanceMetrics",
    "RunBundle",
    "RunDiff",
    "RunSummary",
    "TearsheetError",
    "TearsheetResult",
    "compare_many",
    "compare_runs",
    "compute_metrics",
    "load_run_bundle",
    "render_json",
    "render_markdown",
    "render_multi_run_table",
    "render_tearsheet",
    "render_terminal",
]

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

__all__ = [
    "MetricsConfig",
    "PerformanceMetrics",
    "RunDiff",
    "RunSummary",
    "compare_many",
    "compare_runs",
    "compute_metrics",
    "render_json",
    "render_markdown",
    "render_multi_run_table",
    "render_terminal",
]

"""H3 — Run comparison and diffing.

``mqf backtest compare --runs A B`` diffs two (or more) run artifacts across:
- spec_hash + field-level spec diff
- config_hash + key-level config diff
- data_snapshot_hash + per-table row-count and max-date deltas
- metrics, as absolute and relative differences

Attribution hint: when only one of the three hashes differs, the output names
which one.  When more than one differs, the tool refuses to attribute.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any


@dataclass
class RunSummary:
    """Minimal run metadata needed for comparison."""

    run_id: str
    spec_hash: str
    config_hash: str
    data_snapshot_hash: str
    metrics: dict[str, Any]
    spec_fields: dict[str, Any] = field(default_factory=dict)
    config_fields: dict[str, Any] = field(default_factory=dict)
    data_table_stats: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass
class FieldDiff:
    """A single field that changed between two runs."""

    key: str
    value_a: Any
    value_b: Any


@dataclass
class MetricDiff:
    """Difference in one metric between two runs."""

    metric: str
    value_a: float | None
    value_b: float | None
    abs_diff: float | None
    rel_diff: float | None
    exceeds_threshold: bool


@dataclass
class RunDiff:
    """Complete diff between two runs."""

    run_a: str
    run_b: str

    spec_hash_a: str
    spec_hash_b: str
    spec_changed: bool
    spec_diffs: list[FieldDiff]

    config_hash_a: str
    config_hash_b: str
    config_changed: bool
    config_diffs: list[FieldDiff]

    data_snapshot_hash_a: str
    data_snapshot_hash_b: str
    data_changed: bool
    data_diffs: list[FieldDiff]

    metric_diffs: list[MetricDiff]

    attribution: str  # plain-English attribution sentence or refusal


def compare_runs(
    run_a: RunSummary,
    run_b: RunSummary,
    metric_threshold: float = 0.10,
) -> RunDiff:
    """Diff two run artifacts.

    Args:
        run_a: First run.
        run_b: Second run.
        metric_threshold: Relative change above which a metric is highlighted.
                          Default 10%.

    Returns:
        ``RunDiff`` with attribution hint.
    """
    spec_changed = run_a.spec_hash != run_b.spec_hash
    config_changed = run_a.config_hash != run_b.config_hash
    data_changed = run_a.data_snapshot_hash != run_b.data_snapshot_hash

    spec_diffs = _field_diffs(run_a.spec_fields, run_b.spec_fields)
    config_diffs = _field_diffs(run_a.config_fields, run_b.config_fields)
    data_diffs = _field_diffs(
        _flatten_table_stats(run_a.data_table_stats),
        _flatten_table_stats(run_b.data_table_stats),
    )
    metric_diffs = _compute_metric_diffs(run_a.metrics, run_b.metrics, metric_threshold)

    changed_count = sum([spec_changed, config_changed, data_changed])
    if changed_count == 0:
        attribution = "No differences found anywhere."
    elif changed_count == 1:
        if spec_changed:
            attribution = (
                "Only the strategy spec changed; the metric difference is "
                "attributable to the spec change."
            )
        elif config_changed:
            attribution = (
                "Only the configuration changed; the metric difference is "
                "attributable to the config change."
            )
        else:
            attribution = (
                "Only the data snapshot changed; the metric difference is "
                "attributable to the data refresh."
            )
    else:
        changed_names = [
            n for n, changed in [
                ("spec", spec_changed),
                ("config", config_changed),
                ("data snapshot", data_changed),
            ]
            if changed
        ]
        attribution = (
            f"Multiple sources changed: {' and '.join(changed_names)}. "
            "Cannot attribute the metric difference to a single cause."
        )

    return RunDiff(
        run_a=run_a.run_id,
        run_b=run_b.run_id,
        spec_hash_a=run_a.spec_hash,
        spec_hash_b=run_b.spec_hash,
        spec_changed=spec_changed,
        spec_diffs=spec_diffs,
        config_hash_a=run_a.config_hash,
        config_hash_b=run_b.config_hash,
        config_changed=config_changed,
        config_diffs=config_diffs,
        data_snapshot_hash_a=run_a.data_snapshot_hash,
        data_snapshot_hash_b=run_b.data_snapshot_hash,
        data_changed=data_changed,
        data_diffs=data_diffs,
        metric_diffs=metric_diffs,
        attribution=attribution,
    )


def compare_many(
    runs: list[RunSummary],
    metric_threshold: float = 0.10,
) -> list[RunDiff]:
    """Compare all pairs relative to the first run."""
    if len(runs) < 2:
        raise ValueError("Need at least two runs to compare.")
    return [compare_runs(runs[0], run_b, metric_threshold) for run_b in runs[1:]]


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def render_terminal(diff: RunDiff) -> str:
    """Render a diff as an aligned terminal table."""
    lines: list[str] = []
    lines.append(f"Run comparison: {diff.run_a!r} vs {diff.run_b!r}")
    lines.append("=" * 60)

    lines.append(f"\n[Spec]  hash_a: {diff.spec_hash_a[:12]}…  hash_b: {diff.spec_hash_b[:12]}…")
    if diff.spec_diffs:
        for fd in diff.spec_diffs:
            lines.append(f"  {fd.key:<40} {str(fd.value_a):<20} → {fd.value_b}")
    else:
        lines.append("  (no spec changes)")

    lines.append(
        f"\n[Config]  hash_a: {diff.config_hash_a[:12]}…  hash_b: {diff.config_hash_b[:12]}…"
    )
    if diff.config_diffs:
        for fd in diff.config_diffs:
            lines.append(f"  {fd.key:<40} {str(fd.value_a):<20} → {fd.value_b}")
    else:
        lines.append("  (no config changes)")

    lines.append(
        f"\n[Data]  hash_a: {diff.data_snapshot_hash_a[:12]}…"
        f"  hash_b: {diff.data_snapshot_hash_b[:12]}…"
    )
    if diff.data_diffs:
        for fd in diff.data_diffs:
            lines.append(f"  {fd.key:<40} {str(fd.value_a):<20} → {fd.value_b}")
    else:
        lines.append("  (no data changes)")

    lines.append("\n[Metrics]")
    header = f"  {'Metric':<40} {'Run A':>12} {'Run B':>12} {'Abs':>10} {'Rel%':>8} {'!':>3}"
    lines.append(header)
    lines.append("  " + "-" * 86)
    for md in sorted(diff.metric_diffs, key=lambda x: -(abs(x.rel_diff or 0))):
        flag = " *" if md.exceeds_threshold else "  "
        va = f"{md.value_a:.4f}" if md.value_a is not None else "—"
        vb = f"{md.value_b:.4f}" if md.value_b is not None else "—"
        ab = f"{md.abs_diff:.4f}" if md.abs_diff is not None else "—"
        rl = f"{md.rel_diff * 100:.1f}%" if md.rel_diff is not None else "—"
        lines.append(f"  {md.metric:<40} {va:>12} {vb:>12} {ab:>10} {rl:>8}{flag}")

    lines.append(f"\n[Attribution]\n  {diff.attribution}")
    return "\n".join(lines)


def render_markdown(diff: RunDiff) -> str:
    """Render a diff as a Markdown document."""
    lines: list[str] = []
    lines.append(f"## Run Comparison: `{diff.run_a}` vs `{diff.run_b}`\n")

    lines.append("### Attribution\n")
    lines.append(f"> {diff.attribution}\n")

    lines.append("### Hashes\n")
    lines.append("| Component | Run A | Run B | Changed |")
    lines.append("|-----------|-------|-------|---------|")
    for label, ha, hb, changed in [
        ("Spec", diff.spec_hash_a[:12], diff.spec_hash_b[:12], diff.spec_changed),
        ("Config", diff.config_hash_a[:12], diff.config_hash_b[:12], diff.config_changed),
        ("Data", diff.data_snapshot_hash_a[:12], diff.data_snapshot_hash_b[:12], diff.data_changed),
    ]:
        lines.append(f"| {label} | `{ha}…` | `{hb}…` | {'Yes' if changed else 'No'} |")
    lines.append("")

    if diff.metric_diffs:
        lines.append("### Metrics\n")
        lines.append("| Metric | Run A | Run B | Abs | Rel% | Flag |")
        lines.append("|--------|-------|-------|-----|------|------|")
        for md in sorted(diff.metric_diffs, key=lambda x: -(abs(x.rel_diff or 0))):
            flag = "⚠" if md.exceeds_threshold else ""
            va = f"{md.value_a:.4f}" if md.value_a is not None else "—"
            vb = f"{md.value_b:.4f}" if md.value_b is not None else "—"
            ab = f"{md.abs_diff:.4f}" if md.abs_diff is not None else "—"
            rl = f"{md.rel_diff * 100:.1f}%" if md.rel_diff is not None else "—"
            lines.append(f"| {md.metric} | {va} | {vb} | {ab} | {rl} | {flag} |")
        lines.append("")

    return "\n".join(lines)


def render_json(diff: RunDiff) -> str:
    """Render a diff as machine-readable JSON."""
    return json.dumps(
        {
            "run_a": diff.run_a,
            "run_b": diff.run_b,
            "attribution": diff.attribution,
            "spec": {
                "hash_a": diff.spec_hash_a,
                "hash_b": diff.spec_hash_b,
                "changed": diff.spec_changed,
                "diffs": [
                    {"key": fd.key, "a": fd.value_a, "b": fd.value_b} for fd in diff.spec_diffs
                ],
            },
            "config": {
                "hash_a": diff.config_hash_a,
                "hash_b": diff.config_hash_b,
                "changed": diff.config_changed,
                "diffs": [
                    {"key": fd.key, "a": fd.value_a, "b": fd.value_b} for fd in diff.config_diffs
                ],
            },
            "data": {
                "hash_a": diff.data_snapshot_hash_a,
                "hash_b": diff.data_snapshot_hash_b,
                "changed": diff.data_changed,
                "diffs": [
                    {"key": fd.key, "a": fd.value_a, "b": fd.value_b} for fd in diff.data_diffs
                ],
            },
            "metrics": [
                {
                    "metric": md.metric,
                    "value_a": md.value_a,
                    "value_b": md.value_b,
                    "abs_diff": md.abs_diff,
                    "rel_diff": md.rel_diff,
                    "exceeds_threshold": md.exceeds_threshold,
                }
                for md in diff.metric_diffs
            ],
        },
        indent=2,
        default=str,
    )


def render_multi_run_table(
    runs: list[RunSummary],
    threshold: float = 0.10,
) -> str:
    """Render a multi-run comparison table (for parameter sweeps)."""
    if len(runs) < 2:
        return "Need at least two runs."

    all_metrics = sorted({k for r in runs for k in r.metrics})
    col_width = max(len(str(r.run_id)) for r in runs)
    col_width = max(col_width, 10)

    lines: list[str] = []
    header = f"{'Metric':<40}" + "".join(f"  {r.run_id:>{col_width}}" for r in runs)
    lines.append(header)
    lines.append("-" * len(header))

    for metric in all_metrics:
        values = [r.metrics.get(metric) for r in runs]
        row = f"{metric:<40}"
        for v in values:
            if v is None:
                row += f"  {'—':>{col_width}}"
            elif isinstance(v, float):
                row += f"  {v:>{col_width}.4f}"
            else:
                row += f"  {str(v):>{col_width}}"
        lines.append(row)

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _field_diffs(a: dict[str, Any], b: dict[str, Any]) -> list[FieldDiff]:
    all_keys = sorted(set(a) | set(b))
    return [
        FieldDiff(key=k, value_a=a.get(k), value_b=b.get(k))
        for k in all_keys
        if a.get(k) != b.get(k)
    ]


def _flatten_table_stats(stats: dict[str, dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for table, s in stats.items():
        for k, v in s.items():
            result[f"{table}.{k}"] = v
    return result


def _finite_or_none(value: Any) -> float | None:
    if not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    return float(value)


def _compute_metric_diffs(
    a: dict[str, Any],
    b: dict[str, Any],
    threshold: float,
) -> list[MetricDiff]:
    all_keys = sorted(set(a) | set(b))
    diffs: list[MetricDiff] = []

    for k in all_keys:
        va_raw = a.get(k)
        vb_raw = b.get(k)
        va = _finite_or_none(va_raw)
        vb = _finite_or_none(vb_raw)

        if va is None and vb is None:
            continue

        abs_diff = (vb - va) if va is not None and vb is not None else None
        rel_diff = (
            (abs_diff / abs(va)) if abs_diff is not None and va is not None and va != 0 else None
        )
        exceeds = abs(rel_diff) > threshold if rel_diff is not None else False

        diffs.append(MetricDiff(
            metric=k,
            value_a=va,
            value_b=vb,
            abs_diff=abs_diff,
            rel_diff=rel_diff,
            exceeds_threshold=exceeds,
        ))

    return diffs

# H3 — Run comparison

| | |
|---|---|
| **Version** | v1.0 |
| **Epic** | H — Reporting |
| **Size** | S (half a day) |
| **Depends on** | H1 |
| **Blocks** | — |

## Objective

`mqf backtest compare --runs A B`: a side-by-side diff of two runs' configs, specs, data snapshots,
and metrics, so a performance change can be attributed to its cause.

## Why it matters

Most research time is spent asking "why did this change?" after tweaking a parameter, fixing a
cost constant, or refreshing the data. Without a diff, the honest answer is usually a guess — and
a guess in that position quietly becomes a belief.

## Detailed requirements

1. Diff four things independently and report them separately:
   - `spec_hash` and a field-level spec diff
   - `config_hash` and a key-level config diff
   - `data_snapshot_hash` and per-table row-count and max-date deltas
   - metrics, as absolute and relative differences
2. **Attribution hint:** when only one of the three hashes differs, state plainly which one. "Only
   the data snapshot changed; the metric difference is attributable to the data refresh" is the
   sentence that prevents a great deal of confusion.
3. When more than one hash differs, say so explicitly and refuse to attribute. A partial
   explanation is worse than none here.
4. Highlight metric changes exceeding a configurable threshold (default 10% relative) so a large
   move is not buried in a table of small ones.
5. Support comparing more than two runs for parameter sweeps, rendering a table with one column per
   run.
6. Output in terminal (aligned table), Markdown, and JSON.
7. Compare equity curves directly: overlay chart plus the correlation between the two return
   series. Two runs with a 0.99 correlation and different metrics changed something small; a 0.4
   correlation means a different strategy.

## Acceptance criteria

- [ ] Two runs differing only in a config value produce a config-only diff with the attribution line
- [ ] Two runs differing in spec and data both report, and refuse to attribute
- [ ] Metric changes above the threshold are visually marked
- [ ] Multi-run comparison renders a readable table for a 5-run sweep
- [ ] JSON output is machine-readable for scripted sweeps
- [ ] Comparing a run to itself reports no differences anywhere

## Tests

`tests/unit/reporting/test_compare.py`: hash-diff detection per category, attribution logic
including the refusal case, threshold highlighting, self-comparison identity.

## Traps

- Comparing runs against different data snapshots and drawing a conclusion about the strategy is
  the most common analysis error this tool exists to prevent. Make that warning prominent in the
  output, not a footnote.

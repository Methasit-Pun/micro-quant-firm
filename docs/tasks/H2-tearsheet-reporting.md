# H2 — Tearsheet reporting

| | |
|---|---|
| **Version** | v1.0 |
| **Epic** | H — Reporting |
| **Size** | M (1–2 days) |
| **Depends on** | H1 |
| **Blocks** | G4 report output |

## Objective

Render a run into a self-contained Markdown and HTML report that presents out-of-sample results
first, states every assumption, and cannot be read as more favourable than it is.

## Why it matters

The report is where the operator decides. Its layout is therefore a risk control: if in-sample
results appear first and larger, that is what gets remembered. The design job here is to make the
honest reading the easy one.

## Report structure

```
1. Header        : strategy id, version, hypothesis (verbatim), run_id,
                   spec/config/data hashes, gate verdict if present
2. Verdict box   : PASS/FAIL with failing checks named, or "not yet gated"
3. Out-of-sample : stitched OOS equity curve, drawdown, key metrics
                   ← first, largest, labelled as the evidence
4. Cost reality  : cost as % of gross, cost per trade, trades at minimum
                   commission, breakeven move, cost-stress curve
5. Risk          : drawdown table, position concentration, sector exposure,
                   rule-binding frequency, worst holdings
6. Trade stats   : hit rate, holding period distribution, win/loss
7. Regime split  : metrics per regime with sample sizes
8. Robustness    : parameter surface, baselines, survivorship delta
9. In-sample     : explicitly labelled "not evidence", presented last
10. Assumptions  : slippage model, delisting haircut, settlement, dividend
                   treatment, data limitations, estimated knowledge dates
11. Appendix     : full blotter sample, environment, package versions
```

## Detailed requirements

1. **Self-contained HTML**: charts inlined as SVG or base64 PNG, no CDN, no network at view time.
   The report must open in five years from a folder with no dependencies.
2. Chart library: matplotlib rendered to SVG is sufficient and keeps the artifact static. No
   interactive JavaScript in v1.
3. **Section 10 is mandatory and never collapsed.** Every backtest assumption that could flatter
   the result is listed with its configured value: slippage model and parameters, delisting
   haircut, settlement treatment, dividend adjustment choice, the count of rows with estimated
   knowledge dates, and any active quality waivers. A reader should be able to see what the number
   depends on without reading the config.
4. Charts required: equity curve (net, with the SET benchmark overlaid), underwater drawdown,
   monthly returns heatmap, rolling 12-month Sharpe, exposure over time, cumulative costs against
   cumulative gross return, and the parameter surface heatmap where applicable.
5. **Every chart states its axis units and whether it is net or gross.** An unlabelled equity curve
   is a Rorschach test.
6. Markdown output mirrors the HTML for terminal reading and for diffing between runs.
7. Deterministic rendering: the same run produces byte-identical Markdown. Charts may vary by
   rendering backend, so exclude binary chart data from the determinism test and hash the
   underlying series instead.
8. `mqf report tearsheet --run RUN_ID --format md|html|both`.

## Acceptance criteria

- [ ] HTML opens offline with all charts rendering, no network requests
- [ ] OOS section appears before the in-sample section, which is labelled "not evidence"
- [ ] Assumptions section lists every item in requirement 3, populated from the actual run config
- [ ] Every chart is labelled with units and net/gross status
- [ ] Markdown output is byte-identical across two renders of the same run
- [ ] Report includes the verbatim hypothesis and all three hashes
- [ ] A run with no gate verdict renders "not yet gated" rather than omitting the verdict box

## Tests

`tests/unit/reporting/`: section ordering, assumption completeness (assert every config key in the
required list appears), offline self-containment (parse the HTML and assert no external `src`/`href`),
Markdown determinism.

## Traps

- The temptation is to lead with the best-looking chart. Resist it; the ordering above is
  deliberate and is part of the system's honesty, not a styling preference.
- Benchmark overlay matters more than it seems: a long-only Thai equity strategy that returned 12%
  in a year when SET returned 15% looks good alone and is a failure in context.
- Do not let the assumptions section become a collapsed accordion or a footnote. It is the part a
  future reader will most need and the part most likely to be quietly de-emphasised.

## Config touched

`config/base.yaml`: `reporting.output_dir`, `reporting.benchmark_symbol`,
`reporting.chart_theme`.

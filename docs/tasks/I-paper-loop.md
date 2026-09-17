# Epic I — Paper loop (v2.0)

| | |
|---|---|
| **Version** | v2.0 |
| **Total size** | ~2 weeks |
| **Depends on** | v1.0 complete, at least one strategy with a PASS verdict |
| **Gate to v2.1** | 20 consecutive trading days of signal → order sheet → recorded fills |

Run the strategy forward in real time without money. Requirements V20-01 through V20-08 in
[VERSIONS.md](../VERSIONS.md).

**Entry condition:** no strategy enters the paper loop without a PASS verdict from
[G4](G4-strategy-registry-gate.md). The gate applies to paper promotion as well as live.

---

## I1 — Daily signal runner · M

**Objective.** `mqf signals daily [--date D]`: refresh data, verify quality, build the universe,
compute features, and emit the target portfolio for the next session.

**Requirements.**
1. Pipeline: `data refresh` → `data verify` → universe → features → signal → target weights →
   construction → risk → order sheet. Any step failing aborts the run with a non-zero exit code;
   a half-completed daily run must not produce an order sheet.
2. **Reuses the same code path as the backtest.** The daily runner is the backtest loop's single
   iteration, not a parallel implementation. If they diverge, every backtest result becomes
   irrelevant to what is actually traded — this is the classic failure this design exists to
   prevent, and it should be enforced by a test that runs one backtest day and one daily run on the
   same date and asserts identical target weights.
3. **Idempotent:** re-running for the same date is a no-op that reports the existing result.
4. Quality gate: an unwaived error-severity issue from [C3](C3-data-quality-checks.md) blocks the
   run. Trading on data known to be broken is worse than not trading.
5. Records every run in `meta_daily_run` with status, timing, and the emitted target.

**Acceptance.** Twenty consecutive runs without manual intervention; backtest-vs-daily equivalence
test passes; a second run on the same date changes nothing.

---

## I2 — Paper portfolio state · M

**Objective.** Persistent positions, cash, and cost basis for the paper account, using the same
[E5](E5-ledger-and-accounting.md) ledger as the backtest.

**Requirements.**
1. Same `Ledger` class, different store — no reimplementation.
2. Daily reconciliation identical to the backtest's: `NAV == cash + Σ(qty × close)` to 0.01 THB,
   raising on mismatch.
3. Persisted in DuckDB so state survives restarts; every state change appends to a transaction log.
4. Supports multiple paper portfolios (one per strategy) so two candidates can run simultaneously.
5. Initial capital configurable, defaulting to the real intended capital — paper-trading a
   500,000 THB book when the account holds 50,000 teaches nothing about board-lot friction.

**Acceptance.** Reconciles daily for 20 days; survives a restart with state intact.

---

## I3 — Order sheet · M

**Objective.** A human-readable list of orders to type into the broker, with everything needed to
place them correctly.

**Requirements.**
1. Per order: symbol, side, **lots and shares**, suggested limit price (tick-valid, via
   [E2](E2-market-rules-engine.md)), estimated cost breakdown, resulting weight, and the binding
   risk rules from [F1](F1-risk-rules-engine.md).
2. Header: current NAV, cash, positions, today's signal summary, and any active alerts.
3. **Pre-trade refusal:** an order violating any risk or market rule is not printed as an order. It
   appears in a separate "rejected" section with its reason, so the operator sees what the system
   declined and why.
4. Each order shows its breakeven move ([E1](E1-cost-model.md)). Seeing "this trade needs a 2.1%
   move to break even" next to a marginal signal is the most useful discipline the sheet provides.
5. Output as Markdown and HTML; the HTML is what the operator reads on the morning of execution.
6. Every sheet carries a `sheet_id` tying it to the daily run and the resulting fills.

**Acceptance.** A sheet can be executed by hand with no further calculation; a violating order
never appears in the actionable section.

---

## I4 — Fill entry and reconciliation · M

**Objective.** Record what actually happened and compare it to what was assumed.

**Requirements.**
1. `mqf paper fill --sheet SHEET_ID` entering actual fills: symbol, qty, price, actual fees.
   Accept a CSV import as well as interactive entry, since brokers export confirmations.
2. Unfilled or partially filled orders are recorded as such, with a reason.
3. **Slippage measurement:** actual fill price versus the model's assumed price, per trade and
   aggregated by symbol, ADV bucket, and order size. This is the empirical answer to the biggest
   assumption in [E4](E4-execution-simulator.md).
4. **Cost reconciliation:** actual broker fees versus [E1](E1-cost-model.md)'s prediction. A
   persistent discrepancy means the cost config is wrong, and it is wrong in every backtest ever
   run. Report it prominently.
5. Feedback requirement: when measured slippage or costs exceed modelled values beyond a threshold,
   update the config and **re-gate every affected strategy**. A strategy validated under optimistic
   assumptions is not validated.

**Acceptance.** Slippage and cost reports produced after 20 days; a deliberate cost discrepancy in
a fixture triggers the re-gate warning.

---

## I5 — Scheduling · S

**Objective.** Run the daily pipeline unattended.

**Requirements.**
1. Windows Task Scheduler (primary, per the operator's environment) with a documented setup and a
   PowerShell wrapper; cron equivalent documented for completeness.
2. Timing: after the SET close and after the source publishes EOD data, with a configurable delay
   and a retry if data is not yet available.
3. **Failure notification.** A silent failure is worse than no automation: the operator would
   assume signals were generated. Write a status file on every run, succeed or fail, and notify on
   failure (email or file drop, per [J3](J-monitoring.md)).
4. Never runs on a non-trading day ([B5](B5-trading-calendar.md)).
5. Logs to a rotating file with the run id, exit code, and duration.

**Acceptance.** Ten consecutive unattended runs; an induced failure produces a notification and a
non-zero status file.

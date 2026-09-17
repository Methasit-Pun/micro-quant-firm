# Epic J — Monitoring (v2.1)

| | |
|---|---|
| **Version** | v2.1 |
| **Total size** | ~1.5 weeks |
| **Depends on** | v2.0, with paper fills accumulating |
| **Gate to v3.0** | Divergence alert fires on an injected drift; digest runs unattended for 10 days |

Detect decay and divergence early. Requirements V21-01 through V21-07 in
[VERSIONS.md](../VERSIONS.md).

A strategy that has stopped working looks exactly like a strategy having a bad month, until it is
measured against what the backtest said to expect. This epic builds that measurement.

---

## J1 — Live-versus-backtest tracker · M

**Objective.** Compare realised paper performance to the backtest's expectation, with a confidence
band rather than a point estimate.

**Requirements.**
1. From the strategy's stitched out-of-sample results ([G1](G1-validation-splits.md)), derive the
   expected distribution of N-day returns, Sharpe, hit rate, and turnover — a band, not a single
   number, because a single number is always missed.
2. Track realised values against that band, reporting the percentile of the live result within the
   backtest distribution.
3. **Decay alert** when the realised value sits outside the band for `n_consecutive` periods
   (default 3). One bad month is noise; three consecutive months in the bottom decile is evidence.
4. Track turnover and holding period too. A strategy trading twice as often as its backtest is not
   the strategy that was validated, and that divergence usually appears before the return
   divergence does.
5. Report the live track record length against the minimum track record length from
   [G2](G2-overfit-statistics.md), so the operator can see plainly whether enough time has passed
   to conclude anything at all. Usually it has not, and knowing that prevents both premature
   abandonment and premature confidence.

**Acceptance.** Injecting a synthetic −15% drift triggers the alert within the configured window
and not before. The tracker distinguishes "underperforming" from "statistically distinguishable
from the backtest".

---

## J2 — Risk monitor and kill-switch · M

**Objective.** Daily evaluation of portfolio-level risk independent of any trading activity.

**Requirements.**
1. Run `RiskEngine.check_portfolio` ([F1](F1-risk-rules-engine.md)) daily on the live portfolio.
   Breaches caused by price drift — a winner growing past the position cap — are exactly what this
   catches, and they happen without any order being placed.
2. Report: position weights against caps, sector exposure, liquidity (position value against
   current ADV, which falls when a stock goes quiet), cash, and drawdown from peak.
3. **Drawdown kill-switch** at `RSK_DRAWDOWN`: block new entries and emit a flatten list. The block
   is visible on the order sheet ([I3](I-paper-loop.md)) so it cannot be missed.
4. The kill-switch state persists and requires a deliberate command to clear, with the reason
   journaled. Automatic re-arming after a good day defeats the purpose.
5. Distinguish a breach requiring action (trim a position) from one to note (sector drift within
   tolerance).

**Acceptance.** A simulated drawdown blocks entries and the block appears on the order sheet;
clearing requires an explicit command and writes a journal entry.

---

## J3 — Anomaly alerts · M

**Objective.** Flag events on held names that a systematic strategy would otherwise miss.

**Requirements.**
1. Alerts on held positions: trading halt or SP flag, volume more than N standard deviations above
   normal, gap move beyond a threshold, new announcement in a governance-relevant category
   ([B7](V11-research-depth.md)), a new red flag from [D6](V11-research-depth.md), and approaching
   the price band.
2. **Alert state is persisted** so the same alert does not repeat daily. A monitoring system that
   cries wolf every morning gets ignored within a week, and then the one that matters is ignored too.
3. Severity levels, with only `critical` (halt, fraud-category announcement, red flag on a held
   name) delivered outside the daily digest.
4. Delivery: file drop by default, email optional. No third-party service required.
5. **Alerts inform; they do not act.** No alert triggers an automatic trade. The operator decides,
   and the system records what they decided.

**Acceptance.** A halt on a held name produces a critical alert once, not daily; a resolved alert
clears.

---

## J4 — Daily digest · M

**Objective.** One page the operator reads each morning.

**Requirements.**
1. Sections: portfolio snapshot (NAV, positions, cash, day and month P&L), pending actions from the
   order sheet, alerts, live-versus-backtest status, risk breaches, and data quality status.
2. Markdown and HTML, written to a stable path so it can be bookmarked or opened by the scheduler.
3. Generated even when nothing happened — an absent digest should mean "the pipeline failed", never
   "nothing to report". That distinction is what makes an unattended system trustworthy.
4. Leads with anything requiring action; the routine state comes after.
5. Includes the data snapshot hash and the last successful data refresh time, so a stale pipeline is
   visible on the page the operator already reads.

**Acceptance.** Produced unattended for 10 consecutive days, including days with no trades and no
alerts.

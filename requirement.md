Let me ground this in current SET market facts before drafting — costs, rules, and real events matter a lot at this capital size.Now the real events that shaped SET market structure and matter for strategy design.Alright — senior quant hat on. You asked for the architecture first, so here's the whole system on one page, then I'll walk each layer. I'll flag where the 50k THB constraint and SET's specific market structure force design decisions, because at this size the constraints *are* the design.

*(Not financial/legal advice — this is a technical architecture. Trading Thai equities as a business has SEC Thailand implications; trade your own capital only until you've checked that.)*

## The one-page picture

```
┌─────────────────────────────────────────────────────────────┐
│  GUIDING PRINCIPLE (given 50k THB):                          │
│  Long-only · low-turnover · event/factor-driven ·           │
│  holding days-to-months · edge from RESEARCH not SPEED      │
└─────────────────────────────────────────────────────────────┘

 [1] DATA INTAKE        →  price/vol, fundamentals, filings,
                           Thai-language news, foreign flows
        ↓
 [2] RESEARCH & ALPHA   →  hypothesis → feature → backtest →
     (Claude-assisted)     anti-overfit gauntlet → alpha score
        ↓
 [3] RISK & SIZING      →  hard-coded rules: position caps,
     (never LLM-judged)    liquidity caps, stop rules, exposure
        ↓
 [4] EXECUTION          →  broker API / manual, cost-aware,
                           board-lot & min-commission aware
        ↓
 [5] MONITORING         →  live PnL vs backtest, decay alerts,
     (Claude summarizes)   regime/anomaly flags, kill-switch
        ↑__________________ feedback loop __________________|
```

The critical framing: at 50k you are **not** building a hedge fund, you're building a disciplined *research-and-execution loop for one person*. The value is the process, not the capital. Every layer below is designed around what 50k THB actually permits.

## The capital reality (this constrains everything above)

Before any architecture, the math that dictates the strategy space:

- **Round-trip cost is your enemy.** Retail SET commission runs roughly 0.15–0.25% per side for a cash account, plus a SET trading fee of 0.005%, TSD clearing fee 0.001%, regulatory fee 0.001%, and 7% VAT on the commission. Call it ~0.3–0.5% round-trip. On 50k, that means any strategy turning over frequently bleeds out. **→ forces low turnover.**
- **Board lots are 100 shares.** A 30 THB stock = 3,000 THB per lot. With 50k you realistically hold ~8–15 positions max before lot-sizing gets lumpy. **→ forces concentrated, deliberate positions.**
- **You effectively can't short.** After the 2023–24 reforms, short selling and high-frequency trading were restricted to SET100 constituents, and retail short-selling needs securities borrowing (SBL) with friction and minimums you won't clear at 50k. **→ you are long-only. Design around it.**
- **No meaningful leverage.** Margin needs more capital/credit. **→ cash account only.**

So the entire firm is: **long-only, low-frequency, research-driven, concentrated, on liquid-enough SET names.** Now the layers.

## Layer 1 — Data intake

The foundation. Your edge on a niche market comes disproportionately from *reading things others ignore*, so text matters as much as price here.

| Data type | Source (realistic at 50k) | Why it matters on SET |
|---|---|---|
| Price/volume (EOD) | SET website, broker API, Settrade, yfinance for `.BK` tickers | Baseline for all factor/technical work |
| Fundamentals | SET filings (56-1 One Report), broker research | Value/quality factors |
| Corporate filings & news | SET announcements (Thai), SEC Thailand | Event-driven signals — where LLM reading shines |
| Foreign investor flows | SET publishes daily investor-type breakdown (foreign/institutional/retail/prop) | **SET-specific edge** — flows are published and predictive of short-term moves |
| Short-selling & program-trade data | SET now publishes these post-2023 | Regime/sentiment context |

Architecture note: build a **point-in-time database** from day one. The single most common way retail quants fool themselves is using *today's* restated fundamentals in a backtest of the past — you must store what was known *at each date*. This is the anti-look-ahead discipline baked into the schema, not bolted on later.

## Layer 2 — Research & alpha (Claude-assisted)

This is the brain. The loop per hypothesis:

```
hypothesis → economic rationale → feature → in-sample fit →
out-of-sample test → parameter robustness → cost-adjusted →
regime check → alpha score (or reject)
```

**Where Claude helps:** reading Thai filings/news at volume, proposing hypotheses, drafting backtest code, acting as a skeptical second reviewer on overfitting.
**Where Claude must NOT be the arbiter:** the "is this real" verdict comes from your statistical harness, not Claude's fluent confidence — LLMs overfit spurious *narratives* the same way models overfit spurious *numbers*.

**Where the alpha realistically lives on SET** — and the real events that explain *why* these inefficiencies persist:

1. **Foreign-flow following.** SET publishes daily investor-type flows. Foreign net-selling streaks have driven multi-month index moves — foreign investors were net sellers of 340 billion baht over two years during the recent slump. A slow long-only firm can position around persistent flow regimes. This is a *structural* edge because the data is public but under-exploited by retail.

2. **Governance/fraud avoidance as alpha.** SET has had serious blow-ups: fast-tracked fraud investigations at Energy Absolute and Stark Corp, plus the More Corporation manipulation case. Avoiding these is negative-alpha-avoidance — an LLM screening filings for red flags (auditor changes, related-party loans, sudden receivables spikes) is a genuinely good fit and protects tiny capital from catastrophic single-name loss.

3. **Retail-driven overreaction / mean reversion on mid-caps.** SET is retail-heavy and prone to sentiment swings — the whole 2023–24 saga where retail investors blamed program trading and naked short selling for the market's decline shows how narrative-driven and volatile this market is. Overreaction creates reversion opportunities in liquid mid-caps.

4. **Event-driven (dividends, index rebalancing, earnings drift).** Low-frequency, calendar-known events suit a slow firm and dodge the cost drag.

**Where the alpha is NOT for you:** anything speed-based. Program trading grew to ~30–35% of total SET turnover and HFT now must register — you will lose every microsecond race. Don't play that game.

## Layer 3 — Risk & sizing (hard-coded, never LLM-judged)

Rules, not judgment, in real time:

- **Max position size** (e.g., ≤15% of book per name — with 50k that's ~7,500 THB, ~1–2 board lots)
- **Liquidity cap** — never hold more than X% of a stock's average daily volume, or you can't exit. Critical on illiquid SET small-caps.
- **Portfolio-level stop** and per-name stop rules
- **Sector/factor exposure limits** so you're not accidentally all-in on one theme
- **Regime awareness** — post-2023, SET added a dynamic price band that halts a stock when it moves 10% from the latest price, on top of the ±30% daily ceiling/floor. Your execution logic must respect these or orders will reject.

## Layer 4 — Execution

At your size, **semi-manual is fine and often smarter.** Broker API (Settrade/broker-provided) for automation later, but early on human-approved orders avoid catastrophic bugs. Execution must be board-lot-aware, minimum-commission-aware, and check the price-band/halt state before firing.

## Layer 5 — Monitoring & feedback

Claude's strong zone: daily natural-language summary of live PnL vs. backtest expectation, decay warnings ("this signal's live Sharpe has drifted below its backtest band"), anomaly and news flags on held names, and a hard kill-switch you control. The feedback loop is what turns this from a static bet into a *research firm*.

## The honest limitations (what will actually kill this)

1. **Costs dominate at 50k.** A 0.4% round-trip means a strategy needs meaningful per-trade edge to net positive. This is the hardest constraint.
2. **Long-only + no leverage caps your toolkit** — no market-neutral, no pairs shorting. You're exposed to SET beta; if the index falls 15% (as it did in 2023), you likely fall with it.
3. **Illiquidity is a trap** — small-cap "edges" often can't be entered/exited at the backtested price.
4. **Regime instability** — SET's rules changed materially in 2024 (short-sell curbs, HFT registration, dynamic bands). A backtest spanning the rule change mixes two different market structures. Segment your data by regime.
5. **Single-name catastrophe risk** — STARK/More-style fraud can take a stock to zero. With 8–15 positions, one blowup hurts. Governance screening is risk management, not optional.
6. **Survivorship & data quality** — free Thai data sources are patchy; delisted-stock history is hard to get, which biases backtests optimistic.


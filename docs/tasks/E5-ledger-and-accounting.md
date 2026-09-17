# E5 — Cash and position ledger

| | |
|---|---|
| **Version** | v0.2 |
| **Epic** | E — Market and engine |
| **Size** | M (1–2 days) |
| **Depends on** | E1, B3 |
| **Blocks** | E3, H1, I2 |

## Objective

Track cash, positions, cost basis, realised and unrealised P&L, dividends, and corporate action
effects, with a daily reconciliation that must balance exactly.

## Why it matters

Every performance number derives from this. A ledger that drifts by a few satang per trade is
indistinguishable from a small edge after a thousand trades. The same ledger is reused by the v2.0
paper portfolio and the v3.0 live reconciliation, so a bug here propagates to real money.

## Interface

```python
# mqf/backtest/ledger.py
@dataclass
class PortfolioState:
    cash: Decimal
    settled_cash: Decimal
    positions: dict[str, Position]     # symbol -> qty, avg_cost, opened_on
    nav: Decimal
    peak_nav: Decimal                  # for the drawdown kill-switch
    realised_pnl: Decimal

class Ledger:
    def apply_fill(self, fill: Fill, d: date) -> None: ...
    def apply_corporate_action(self, action: CorporateAction, d: date) -> None: ...
    def mark_to_market(self, prices: Mapping[str, Decimal], d: date) -> None: ...
    def reconcile(self) -> ReconciliationResult:
        """Must balance to 0.01 THB or raise."""
    def snapshot(self, d: date) -> LedgerSnapshot: ...
```

## Detailed requirements

1. **Decimal throughout**, matching [E1](E1-cost-model.md). Rounding to 0.01 THB at every cash
   movement, in the same direction a broker would round.
2. **Cost basis: average cost** (document the choice). Thai tax treatment differs from the
   accounting method used for performance; performance reporting uses average cost, and the tax
   export in v4.0 can apply its own method over the same trade records.
3. **Dividends:** credited on `pay_date`, not `ex_date`, for cash purposes, while the price effect
   occurs on `ex_date`. Apply the withholding tax (default 10% for individuals, PRD Q5) and record
   gross, tax, and net separately so the tearsheet can show dividend contribution honestly.
4. **Stock dividends and splits** adjust share count on `ex_date` and adjust average cost so cost
   basis per share stays economically consistent. A split must not create or destroy P&L —
   assert this in a test.
5. **Settlement:** track `cash` and `settled_cash` separately with T+2 (configurable). Buying power
   uses `settled_cash` when `settlement_available_immediately = false`
   ([F2](F2-portfolio-construction.md)).
6. **`reconcile()` runs every day** and raises on a mismatch beyond 0.01 THB:
   `NAV == cash + Σ(qty × close)` and
   `NAV == initial_capital + realised_pnl + unrealised_pnl + dividends_net − total_costs`.
   Both identities must hold; checking only the first hides sign errors in the second.
7. **Never a negative position or negative cash.** Either raises — the risk engine and construction
   layer are responsible for preventing them, and the ledger is the last line that proves they did.
8. Full audit trail: every state change appends a row to a transaction log (fill, dividend, split,
   mark-to-market) so any day's NAV can be explained line by line.
9. **Delisting:** on the delisting date, close the position at the last available price with the
   configured haircut and record it as a distinct event type, not as an ordinary sale. A fraud
   delisting at a 100% haircut should be visibly different on the blotter from a routine exit.

## Acceptance criteria

- [ ] Daily reconciliation holds across a full reference backtest, both identities, to 0.01 THB
- [ ] A 2-for-1 split doubles share count, halves average cost, and changes NAV by exactly zero
- [ ] A cash dividend credits on `pay_date`, net of withholding, and is reported gross/tax/net
- [ ] Buying with unsettled proceeds is blocked under the conservative settlement setting
- [ ] A negative position attempt raises
- [ ] The transaction log explains every NAV change on a sampled day (hand-checked)
- [ ] A delisted position closes with the haircut and a distinct event type

## Tests

`tests/golden/test_ledger.py`: a scripted 60-day sequence with two buys, a partial sell, a split, a
cash dividend, a stock dividend, and a delisting, with hand-computed expected cash, positions, and
NAV at each step. This is the single most valuable golden test in the project — every performance
number depends on it.

## Traps

- Dividend **ex-date price drop plus pay-date cash credit** is a timing gap of weeks. Getting this
  wrong makes a dividend strategy look either brilliant or broken.
- Average cost after a partial sell is a common error: the sale realises P&L against average cost,
  and average cost per share does not change.
- Do not let `mark_to_market` use an adjusted price while the position was booked at a raw price.
  Pick one convention (recommendation: raw prices in the ledger, adjustment only in features) and
  assert it in the reconciliation.

## Config touched

`config/base.yaml`: `tax.dividend_withholding_rate`, `ledger.cost_basis_method`,
`ledger.settlement_days`.

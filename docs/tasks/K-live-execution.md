# Epic K — Assisted live execution (v3.0)

| | |
|---|---|
| **Version** | v3.0 |
| **Total size** | ~3 weeks |
| **Depends on** | v2.1, plus one full quarter of paper trading with slippage matching backtest |
| **Gate to v3.1** | 10 real orders placed, each approved, reconciled to the ledger |

> **Precondition, restated.** Do not start this epic until the paper loop has run for at least one
> full quarter and [I4](I-paper-loop.md)'s slippage measurement is consistent with the backtest
> assumption. Automating an unvalidated loop only makes mistakes faster, and this is the first
> epic that can lose real money through a bug.

Requirements V30-01 through V30-10 in [VERSIONS.md](../VERSIONS.md). Every task here is written
defensively: the default behaviour in each is to refuse, and the burden of proof is on the code
path that wants to act.

---

## K1 — Broker adapter · L

**Objective.** A typed interface to a real broker (Settrade or equivalent), with credentials never
touching config or logs.

**Requirements.**
1. `BrokerAdapter` protocol: `place(order) -> OrderAck`, `cancel(order_id)`, `status(order_id)`,
   `positions()`, `balances()`. One concrete implementation for the chosen broker; the protocol
   exists so [E3](E3-backtest-core.md)'s simulator and this adapter are interchangeable at the call
   site — the strategy and risk code never know which one they are talking to.
2. **Credentials via OS keyring or environment variable only.** Never in `config/*.yaml`, never
   logged, never in a run artifact. A redaction processor (stubbed in [A1](A1-repo-scaffold.md))
   scrubs any string matching a credential pattern before it reaches a log sink.
3. Rate limiting and exponential backoff on 429/5xx; a circuit breaker that opens after N
   consecutive failures and requires a manual reset — an automated retry loop hammering a broken
   broker connection is its own risk.
4. Every request and response logged to an append-only audit file, credentials redacted, timestamp
   and correlation id on every line.
5. A `--dry-run` transport that logs what would be sent without any network call, used for every
   test and for every default invocation ([K2](K-live-execution.md)).

**Acceptance.** A credential scan of `runs/` and all logs after a full test suite run finds zero
matches. The circuit breaker opens under simulated repeated failure and requires a manual command
to close.

---

## K2 — Approval gate · M

**Objective.** No order reaches the broker without an explicit, per-order human confirmation.

**Requirements.**
1. **Dry-run is the default in every environment**, including production. Live mode requires three
   separate deliberate acts: an explicit `--live` flag, a `live_trading_enabled: true` config
   value, and a typed confirmation phrase entered interactively per session. Missing any one of the
   three falls back to dry-run silently succeeding rather than erroring — the safe path is never
   the one that requires noticing a failure.
2. Approval is **per order**, not per batch. The operator sees each order (symbol, side, qty,
   price, cost estimate, binding risk rules) and confirms individually. A "confirm all" shortcut is
   deliberately not provided in v3.0: at 8–15 positions the friction is small and the protection is
   large.
3. A rejected order at approval time is logged with the operator's stated reason (free text,
   optional) so the research journal ([G4](G4-strategy-registry-gate.md)) eventually shows not just
   what the system proposed but what the operator actually chose to do.
4. Approval UI is CLI-based (a prompt per order) for v3.0; nothing here requires a web app.

**Acceptance.** A fresh checkout with default config cannot place a live order without all three
enabling actions present — verified by a test that asserts every combination missing one of the
three results in dry-run behaviour. A rejected order is logged with its reason.

---

## K3 — Order lifecycle and idempotency · M

**Objective.** Track every order from submission to terminal state, and make resubmission safe.

**Requirements.**
1. Every order carries a generated **client order ID** before it is sent. On a retry (network
   timeout, process restart), the same client order ID is reused; the broker adapter must treat a
   duplicate submission of the same client order ID as a status query, not a new order.
2. Lifecycle states: `PENDING` → `SUBMITTED` → `PARTIAL` / `FILLED` / `CANCELLED` / `REJECTED`,
   persisted after every transition so a crash mid-lifecycle leaves a resumable record.
3. On process restart, reconcile any order left in a non-terminal state by querying `status()`
   before doing anything else — never assume an order's outcome from local state alone.
4. Full audit log of every lifecycle transition, timestamped, feeding the same redaction pipeline
   as [K1](K-live-execution.md).

**Acceptance.** Killing the process mid-submit and restarting does not duplicate the order, verified
by asserting exactly one order exists at the broker (or the simulator, in test) after the sequence
kill → restart → reconcile.

---

## K4 — Daily reconciliation · M

**Objective.** Broker-reported positions, cash, and fees must match the internal ledger every day,
or trading stops.

**Requirements.**
1. Compare broker `positions()` and `balances()` against [E5](E5-ledger-and-accounting.md)'s
   `PortfolioState` after each session. Any discrepancy beyond a small tolerance (a few satang, to
   allow for rounding) is a **hard halt**: no new orders until manually resolved.
2. Fee reconciliation against [E1](E1-cost-model.md)'s prediction feeds the same feedback loop as
   [I4](I-paper-loop.md) — a persistent mismatch means the cost config is wrong and downstream
   validation was run against a bad model.
3. Reconciliation report is part of the daily digest ([J4](J-monitoring.md)) and is the first thing
   the operator reads each morning that live trading is active.
4. Resolving a halt requires an explicit command and a journaled reason; there is no automatic
   clear.

**Acceptance.** A deliberately corrupted reconciliation fixture halts trading; the halt requires a
manual command to clear and the clearance is journaled.

---

## K5 — Hard kill-switch · S

**Objective.** One command cancels every working order and blocks all new submissions,
independent of any other system state.

**Requirements.**
1. `mqf live kill` — cancels all open orders at the broker, sets a persistent
   `trading_halted = true` flag checked before any submission path, and logs the invocation with a
   timestamp and, if given, a reason.
2. Works even if the reconciliation or risk monitor has already crashed — it is the last line of
   defence and must not depend on the health of anything else. Implement it as directly as possible
   against the broker adapter, with the fewest intermediate layers.
3. Clearing the halt is a separate, explicit command, never automatic.
4. Tested against the broker's real cancel-all endpoint if one exists; otherwise iterates and
   cancels each open order individually with a report of any that failed to cancel.

**Acceptance.** Invoking the kill-switch during a simulated open-order state cancels every order
and blocks a subsequent submission attempt, verified without depending on any other running
component.

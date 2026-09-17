# G4 — Promotion gate and strategy registry

| | |
|---|---|
| **Version** | v1.0 |
| **Epic** | G — Validation |
| **Size** | M (1–2 days) |
| **Depends on** | G2, G3 |
| **Blocks** | v1.0 sign-off, v2.0 promotion |

## Objective

Aggregate every validation check into a single PASS/FAIL verdict, persist it in a strategy
registry, and make promotion impossible without it.

## Why it matters

[PRD goal G3](../PRD.md): promotion is code-gated, not human-gated. The operator is simultaneously
the researcher, the risk manager, and the person who wants the strategy to work. The gate is the
part of the system that is allowed to disagree with them.

## Interface

```python
# mqf/validation/gate.py
@dataclass(frozen=True)
class CheckResult:
    check_id: str
    passed: bool
    value: float | str
    threshold: float | str
    severity: Literal["required", "advisory"]
    explanation: str

@dataclass(frozen=True)
class GateVerdict:
    strategy_id: str
    strategy_version: int
    verdict: Literal["PASS", "FAIL"]
    checks: tuple[CheckResult, ...]
    trials_used: int
    theme: str
    spec_hash: str
    config_hash: str
    data_snapshot_hash: str
    evaluated_at: datetime
    report_path: Path

def run_gauntlet(spec: StrategySpec, cfg: GauntletConfig, use_holdout: bool = False) -> GateVerdict: ...
```

## Checks aggregated

| Check ID | Source | Severity | Default threshold |
|---|---|---|---|
| `GATE_OOS_POSITIVE` | [G1](G1-validation-splits.md) | required | Stitched OOS return > 0 net of costs |
| `GATE_OOS_SHARPE` | G1 + [H1](H1-metrics-library.md) | required | OOS Sharpe ≥ 0.5 |
| `GATE_DSR` | [G2](G2-overfit-statistics.md) | required | Deflated Sharpe > 0 at 95% confidence |
| `GATE_PBO` | G2 | required | PBO < 0.5 |
| `GATE_TRACK_LENGTH` | G2 | advisory | Minimum track record length reported |
| `GATE_PARAM_ROBUST` | [G3](G3-robustness-suite.md) | required | No knife-edge; chosen parameter not the grid maximum |
| `GATE_COST_STRESS` | G3 | required | Positive at 2× costs |
| `GATE_COST_SHARE` | G3 | required | Costs < 50% of gross return |
| `GATE_REGIME` | G3 | required | Edge present in more than one regime, or a stated reason |
| `GATE_SURVIVORSHIP` | G3 | required | Delta computed, or explicitly marked unquantified |
| `GATE_BASELINE_RANDOM` | G3 | required | Beats random entry at the 95th percentile |
| `GATE_BASELINE_SHUFFLE` | G3 | required | Beats shuffled signal at the 95th percentile |
| `GATE_BASELINE_BUYHOLD` | G3 | required | Beats equal-weight buy-and-hold net of costs |
| `GATE_MAX_DD` | H1 | required | OOS max drawdown within `risk.max_acceptable_dd` |
| `GATE_TURNOVER` | H1 | advisory | Turnover consistent with the low-frequency mandate |
| `GATE_CAPACITY` | H1 | required | Capacity at modelled participation ≥ planned capital |
| `GATE_DATA_QUALITY` | [C3](C3-data-quality-checks.md) | required | No unwaived error-severity quality issues |
| `GATE_HYPOTHESIS` | [D4](D4-strategy-spec.md) | required | Non-trivial stated economic rationale |

**Verdict rule:** PASS only if every `required` check passes. Advisory checks are reported and
never block. There is no partial pass and no score to interpret.

## Detailed requirements

1. **Registry** in `meta_strategy_registry`, keyed by `(strategy_id, version)`, holding: status
   (`CANDIDATE` / `PASSED` / `PROMOTED` / `RETIRED` / `REJECTED`), `trials_used`, the latest
   verdict, and the promotion timestamp.
2. **`mqf strategy promote` refuses** unless the latest verdict for that exact `(id, version,
   spec_hash)` is PASS. Editing a spec after passing invalidates the verdict, because
   `spec_hash` changes — promoting an edited strategy requires re-running the gate.
3. **Verdict expiry:** a PASS older than `gate.verdict_ttl_days` (default 180) reverts to
   `CANDIDATE`. Markets and data change; a verdict from last year is not evidence about today.
4. **Report** in Markdown and JSON at `runs/gauntlet/<strategy_id>_v<version>_<timestamp>/`,
   containing every check with its value, threshold, and explanation; the stitched OOS tearsheet;
   the parameter surface; the trial count; and, verbatim at the top, the spec's `hypothesis`.
   A FAIL report leads with **why**, in plain language.
5. **Append-only research journal** at `runs/journal.md`: one entry per gauntlet run with
   timestamp, strategy, theme, verdict, trials to date, and the operator's stated reason for the
   run. This is the record that makes the trial count meaningful months later.
6. **No override path in code.** Thresholds change only by editing `config/base.yaml`, which
   changes `config_hash`, which appears in every subsequent verdict. A threshold loosened to pass a
   specific strategy is therefore permanently visible in that strategy's record. This is the
   correct design for a single-operator system: the operator can always change their own rules, so
   the goal is to make doing so *evident* rather than to pretend it can be prevented.
7. `mqf strategy list` shows every strategy with status, last verdict, trial count, and verdict
   age — the operator's dashboard for what is actually trustworthy.

## Acceptance criteria

- [ ] **The overfit reference strategy ([E6](E6-reference-strategy.md)) receives FAIL**, and the
      report names the failing checks. *This is the headline acceptance criterion for v1.0.*
- [ ] A plausible reference strategy produces a complete report whose numbers reconcile by hand
- [ ] `mqf strategy promote` refuses on a FAIL, and on a PASS whose `spec_hash` no longer matches
- [ ] Editing a spec after a PASS reverts status to `CANDIDATE`
- [ ] A verdict older than the TTL reverts to `CANDIDATE`
- [ ] Every gauntlet run appends a journal entry and increments the theme's trial count
- [ ] No function in `gate.py` accepts a bypass or force argument (introspection test)
- [ ] Gauntlet completes in under 15 minutes for the reference strategy

## Traps

- The temptation, when nothing passes, is to loosen a threshold. **A gate that never fails is
  decoration.** If several months of honest research produce no PASS, that is a real finding about
  this market at this cost level, and [ROADMAP.md §5](../ROADMAP.md) treats it as a legitimate
  outcome rather than a problem to engineer around.
- Do not add a numeric overall score. A score invites "it is close enough". Binary verdicts with
  named failures do not.
- The `hypothesis` check is not ceremony. A strategy nobody can explain economically is a
  data-mining result, and [G2](G2-overfit-statistics.md) already showed how many of those appear by
  chance.

## Config touched

`config/base.yaml`: `gate.*` thresholds, `gate.verdict_ttl_days`, `risk.max_acceptable_dd`.

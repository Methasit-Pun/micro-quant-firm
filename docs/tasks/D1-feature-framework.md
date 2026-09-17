# D1 — Feature framework and leakage harness

| | |
|---|---|
| **Version** | v0.2 |
| **Epic** | D — Features |
| **Size** | L (3–5 days) |
| **Depends on** | C2, C4 |
| **Blocks** | D2, D3, D4, D5–D7, E3 |

## Objective

A declarative framework for computing features over a point-in-time panel, with dependency
resolution, caching, and a generic leakage test that any feature must pass.

## Why it matters

Features are where look-ahead bias reappears even when the store is correct: a centred rolling
mean, a `shift(-1)`, a `fillna(method="bfill")`, or a z-score computed over the full sample all
leak the future. A framework that makes the correct thing easy and the incorrect thing testable is
worth more than any individual feature.

## Interface

```python
# mqf/features/base.py
class Feature(Protocol):
    name: str
    lookback_days: int
    dependencies: tuple[str, ...]      # other feature names, or raw columns
    params: Mapping[str, Any]

    def compute(self, panel: Panel, as_of: date) -> pl.DataFrame:
        """Return (symbol, date, <name>). Must not read beyond as_of."""

# mqf/features/engine.py
def compute_features(
    reader: AsOfReader,
    features: Sequence[Feature],
    universe: pl.DataFrame,
    start: date,
    end: date,
    as_of: date,
) -> pl.DataFrame:
    """Wide panel: (date, symbol, feature_1..feature_n). Resolves dependencies, warms up lookbacks."""

# mqf/features/registry.py
@register("mom_12_1")
class Momentum12m1m(Feature): ...
```

## Detailed requirements

1. **Registry by name.** Features are addressed by string in a `StrategySpec`
   ([D4](D4-strategy-spec.md)), so the registry is the coupling point. Registering a duplicate name
   is an error.
2. **Dependency resolution** via topological sort; a cycle is a startup error, not a runtime hang.
3. **Warm-up handling.** The engine fetches `start - max_lookback` (in *trading* days, via
   [B5](B5-trading-calendar.md)) so the first output date is fully warmed. Rows inside the warm-up
   window are dropped, never emitted with partial windows.
4. **Rolling windows are backward-only.** Provide sanctioned helpers (`rolling_mean`,
   `rolling_std`, `rolling_zscore`, `pct_change`, `rank_cross_section`) and forbid raw
   `.rolling(center=True)` and any negative shift with a lint rule plus a test that greps for
   `shift(-`.
5. **Cross-sectional operations** (rank, z-score across symbols on one date) are computed per date
   using only that date's data, and must handle a changing universe without forward-filling a name
   that left the universe.
6. **Missing data policy is explicit per feature**: `skip` (produce null), `ffill_limit(n)`, or
   `error`. There is no framework-wide default fill, because a silent fill is a silent assumption.
7. **Caching** keyed by `(feature_name, params_hash, snapshot_hash, date_range, universe_hash)`,
   written to `data/cache/`. A cache hit must be provably identical to a recompute (test it).
   *(P2 — may be deferred to v1.1.)*
8. **Leakage harness** (`mqf features leakage-test`): for a feature and a cut date `T`,
   - compute the feature over the full history;
   - recompute with all input data after `T` deleted;
   - assert the two outputs are identical for every date ≤ `T`.
   Any feature failing this is leaking. This runs in CI for every registered feature.
9. Performance: computing 10 features over 300 symbols × 10 years completes in under 20 s.

## Acceptance criteria

- [ ] A feature with a 250-day lookback produces no output before the warm-up completes
- [ ] The leakage harness passes for every registered feature and **fails** for a deliberately
      leaky test feature that uses `shift(-1)`
- [ ] A dependency cycle raises at registration time with a clear message
- [ ] Cross-sectional rank on a date with a changed universe does not reference a departed symbol
- [ ] Cache hit and recompute produce identical frames
- [ ] Performance target met on the reference panel

## Tests

`tests/unit/features/`: registry duplication, topological sort, warm-up boundaries, each helper's
window alignment, missing-data policies, and the leakage harness against both a clean and a
deliberately leaky feature.

## Traps

- **Calendar days vs trading days.** A 20-day lookback means 20 *trading* days. Using calendar days
  silently shortens windows across Songkran and year-end.
- Cross-sectional z-scores computed over the whole sample rather than per date is the most common
  subtle leak, and it makes almost any signal look predictive.
- Warm-up data must come from the same `as_of` read as the main window; fetching warm-up separately
  with a later `as_of` reintroduces the bug the store prevents.

## Config touched

`config/base.yaml`: `features.cache_enabled`, `features.cache_dir`.

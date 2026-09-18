"""Epic G -- the validation gauntlet.

Layer order (see pyproject.toml import-linter contracts): `mqf.validation`
sits below `mqf.reporting` and above `mqf.backtest`/`mqf.strategy`/
`mqf.features`/`mqf.universe`/`mqf.data`. It reads market data only through
`AsOfReader` (never `fact_*` tables or `duckdb.connect` directly).

    from mqf.validation import build_gauntlet_config, run_gauntlet

    verdict = run_gauntlet(spec, build_gauntlet_config(app_config, window), reader)
    assert verdict.verdict in ("PASS", "FAIL")
"""

from mqf.validation.gate import (
    CheckResult,
    GateVerdict,
    GauntletConfig,
    build_gauntlet_config,
    run_gauntlet,
)
from mqf.validation.registry import PromotionRefused, RegistryEntry, StrategyRegistry
from mqf.validation.runner import (
    EngineConfigBundle,
    SplitResult,
    SplitResults,
    run_split_backtests,
    stitch_oos_curve,
)
from mqf.validation.splits import (
    DEFAULT_EMBARGO_DAYS,
    DEFAULT_HOLDOUT_MONTHS,
    Split,
    anchored_walk_forward,
    compute_min_embargo_days,
    simple_split,
    split_holdout,
    validate_embargo,
    walk_forward,
)
from mqf.validation.trials import TrialCounter, append_journal, record_holdout_use

__all__ = [
    "DEFAULT_EMBARGO_DAYS",
    "DEFAULT_HOLDOUT_MONTHS",
    "CheckResult",
    "EngineConfigBundle",
    "GateVerdict",
    "GauntletConfig",
    "PromotionRefused",
    "RegistryEntry",
    "Split",
    "SplitResult",
    "SplitResults",
    "StrategyRegistry",
    "TrialCounter",
    "anchored_walk_forward",
    "append_journal",
    "build_gauntlet_config",
    "compute_min_embargo_days",
    "record_holdout_use",
    "run_gauntlet",
    "run_split_backtests",
    "simple_split",
    "split_holdout",
    "stitch_oos_curve",
    "validate_embargo",
    "walk_forward",
]

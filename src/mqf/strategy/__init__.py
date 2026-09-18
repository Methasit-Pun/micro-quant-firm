"""Strategy package: StrategySpec format, loader, and expression validation."""

from mqf.strategy.loader import SpecLoadError, load_spec, load_spec_from_dict
from mqf.strategy.signal import SignalFn, build_signal_fn
from mqf.strategy.spec import (
    EntryDef,
    ExitDef,
    FeatureRef,
    RebalanceDef,
    SignalDef,
    SizingDef,
    StrategySpec,
    validate_spec_against_registry,
)

__all__ = [
    "EntryDef",
    "ExitDef",
    "FeatureRef",
    "RebalanceDef",
    "SignalDef",
    "SignalFn",
    "SizingDef",
    "SpecLoadError",
    "StrategySpec",
    "build_signal_fn",
    "load_spec",
    "load_spec_from_dict",
    "validate_spec_against_registry",
]

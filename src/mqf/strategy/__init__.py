"""Strategy package: StrategySpec format, loader, and expression validation."""

from mqf.strategy.loader import SpecLoadError, load_spec, load_spec_from_dict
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
    "SizingDef",
    "SpecLoadError",
    "StrategySpec",
    "load_spec",
    "load_spec_from_dict",
    "validate_spec_against_registry",
]

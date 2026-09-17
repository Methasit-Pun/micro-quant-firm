"""Features package: framework, registry, engine, and feature libraries.

Import this package to populate the feature registry.  After importing,
``registry.all_features()`` will return every registered feature.
"""

# Import feature libraries to trigger @register decorators
import mqf.features.flow  # noqa: F401
import mqf.features.price_volume  # noqa: F401
from mqf.features.base import Feature, Panel
from mqf.features.engine import (
    CyclicDependencyError,
    FeatureComputeError,
    compute_features,
    leakage_test,
)
from mqf.features.helpers import (
    pct_change,
    rank_cross_section,
    rolling_mean,
    rolling_std,
    rolling_sum,
    rolling_zscore,
    zscore_cross_section,
)
from mqf.features.registry import (
    DuplicateFeatureError,
    UnknownFeatureError,
    all_features,
    get_feature,
    instantiate_feature,
    is_registered,
    register,
)

__all__ = [
    "CyclicDependencyError",
    "DuplicateFeatureError",
    "Feature",
    "FeatureComputeError",
    "Panel",
    "UnknownFeatureError",
    "all_features",
    "compute_features",
    "get_feature",
    "instantiate_feature",
    "is_registered",
    "leakage_test",
    "pct_change",
    "rank_cross_section",
    "register",
    "rolling_mean",
    "rolling_std",
    "rolling_sum",
    "rolling_zscore",
    "zscore_cross_section",
]

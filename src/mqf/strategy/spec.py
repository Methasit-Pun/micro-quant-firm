"""StrategySpec — the declarative strategy format.

A StrategySpec describes a complete strategy in pure data.  It is the contract
between the feature layer, the backtest engine, the risk engine, and the
validation gauntlet.  The spec is hashable: two runs with the same spec_hash
used identical strategy logic.

Format spec: docs/tasks/D4-strategy-spec.md
Architecture: docs/ARCHITECTURE.md §4.4
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from mqf.strategy.expression import ExpressionError, parse_expressions

_MIN_HYPOTHESIS_LENGTH = 50


class _StrictModel(BaseModel):
    """Unknown keys are hard errors, never silently ignored."""

    model_config = ConfigDict(extra="forbid", frozen=True)


# ---------------------------------------------------------------------------
# Sub-models
# ---------------------------------------------------------------------------


class FeatureRef(_StrictModel):
    """A reference to a registered feature, with optional parameter overrides."""

    name: str
    params: dict[str, Any] = Field(default_factory=dict)


class SignalDef(_StrictModel):
    """How features map to a per-symbol score."""

    expression: str
    filters: list[str] = Field(default_factory=list)


class EntryDef(_StrictModel):
    """How the engine selects positions to enter."""

    rank: Literal["top_n", "threshold", "all"] = "top_n"
    n: int | None = None
    min_score: float | None = None


class HoldingExitRule(_StrictModel):
    """Exit when position has been held at least this many days."""

    holding_days_gte: int


class ScoreBelowExitRule(_StrictModel):
    """Exit when signal score drops below threshold."""

    score_below: float


class StopLossExitRule(_StrictModel):
    """Exit when position loss exceeds this fraction of cost basis."""

    stop_loss_pct: float


ExitRule = HoldingExitRule | ScoreBelowExitRule | StopLossExitRule


class ExitDef(_StrictModel):
    """Collection of exit rules (any rule being triggered exits the position)."""

    rules: list[HoldingExitRule | ScoreBelowExitRule | StopLossExitRule] = Field(
        default_factory=list
    )


class RebalanceDef(_StrictModel):
    """Rebalance schedule and execution timing."""

    frequency: Literal["daily", "weekly", "monthly", "on_signal"]
    day: Literal["monday", "tuesday", "wednesday", "thursday", "friday"] | None = None
    execution: str  # validated below; same_close is rejected with a helpful message

    @field_validator("execution")
    @classmethod
    def _validate_execution(cls, v: str) -> str:
        if v == "same_close":
            raise ValueError(
                "execution='same_close' is not allowed: executing at the close of the "
                "signal date is look-ahead bias. Use 'next_open' or 'next_close'."
            )
        if v not in ("next_open", "next_close"):
            raise ValueError(
                f"execution must be 'next_open' or 'next_close', got {v!r}."
            )
        return v


class SizingDef(_StrictModel):
    """Position sizing method."""

    method: Literal["equal_weight", "score_weight", "inverse_vol"]
    target_positions: int


# ---------------------------------------------------------------------------
# StrategySpec
# ---------------------------------------------------------------------------


class StrategySpec(_StrictModel):
    """Complete declarative description of a strategy.

    Every field is validated at construction time.  A spec that loads without
    error is safe to pass to the backtest engine and validation gauntlet.
    """

    id: str
    hypothesis: str
    version: int = 1
    author: str = ""
    created: date = Field(default_factory=date.today)
    theme: str = ""
    """Research theme for the G2 trial counter (e.g. 'mean_reversion', 'foreign_flow').

    Twelve variants of one idea are twelve trials of that idea, not twelve
    independent discoveries — the counter aggregates by theme, not spec_hash.
    Defaults to `id` when unset, which is conservative (each untagged spec
    counts as its own theme) rather than silently pooling unrelated strategies.
    """

    universe: str  # named preset from config/base.yaml universes

    features: list[FeatureRef]
    signal: SignalDef
    entry: EntryDef = Field(default_factory=EntryDef)
    exit: ExitDef = Field(default_factory=ExitDef)
    rebalance: RebalanceDef
    sizing: SizingDef

    params: dict[str, Any] = Field(default_factory=dict)
    param_grid: dict[str, list[Any]] = Field(default_factory=dict)

    @field_validator("hypothesis")
    @classmethod
    def _hypothesis_non_trivial(cls, v: str) -> str:
        stripped = v.strip()
        if len(stripped) < _MIN_HYPOTHESIS_LENGTH:
            raise ValueError(
                f"hypothesis must be at least {_MIN_HYPOTHESIS_LENGTH} characters "
                f"(got {len(stripped)}).  A strategy without a stated economic rationale "
                "is a data-mining result."
            )
        return stripped

    @field_validator("id")
    @classmethod
    def _id_non_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("id must not be empty")
        return v.strip()

    @model_validator(mode="after")
    def _validate_signal_expressions(self) -> StrategySpec:
        """Parse and validate the signal expression and all filter expressions."""
        declared = frozenset(f.name for f in self.features)
        try:
            parse_expressions(
                self.signal.expression,
                self.signal.filters,
                declared,
            )
        except ExpressionError as exc:
            raise ValueError(str(exc)) from exc
        return self

    @model_validator(mode="after")
    def _validate_param_grid(self) -> StrategySpec:
        """Check param_grid keys against params and feature params.

        Every param_grid key must appear in params or a feature's params,
        and the current value must be a member of the grid.
        """
        for key, grid_values in self.param_grid.items():
            # Check params
            if key in self.params:
                if self.params[key] not in grid_values:
                    raise ValueError(
                        f"param_grid[{key!r}] = {grid_values}, but params[{key!r}] = "
                        f"{self.params[key]!r} is not in the grid.  The current value "
                        "must be one of the grid values."
                    )
                continue
            # Check feature params
            found = False
            for feat in self.features:
                if key in feat.params:
                    if feat.params[key] not in grid_values:
                        raise ValueError(
                            f"param_grid[{key!r}] = {grid_values}, but feature "
                            f"{feat.name!r}.params[{key!r}] = {feat.params[key]!r} "
                            "is not in the grid."
                        )
                    found = True
                    break
            if not found:
                raise ValueError(
                    f"param_grid[{key!r}] has no corresponding entry in params or any "
                    f"feature's params.  Keys in params: {sorted(self.params)}."
                )
        return self

    def effective_theme(self) -> str:
        """The theme to bucket trials under: the declared `theme`, or `id` if unset."""
        return self.theme.strip() or self.id

    def spec_hash(self) -> str:
        """Stable SHA-256 over the canonical form.

        Stable against comment and key-order changes.  Changing any value
        changes the hash.
        """
        canonical = _canonicalize(self.model_dump(mode="python"))
        blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def to_canonical_yaml(self) -> str:
        """Render the spec to a canonical (sorted-key) YAML string."""
        import yaml

        data = _canonicalize(self.model_dump(mode="python"))
        return yaml.dump(data, sort_keys=True, allow_unicode=True, default_flow_style=False)


def _canonicalize(value: Any) -> Any:
    """Convert to JSON-safe, order-stable primitives."""
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _canonicalize(v) for k, v in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_canonicalize(v) for v in value]
    return value


# ---------------------------------------------------------------------------
# Validation entry point (also called by the CLI)
# ---------------------------------------------------------------------------


def validate_spec_against_registry(spec: StrategySpec) -> None:
    """Check that every feature referenced in the spec is registered.

    Raises ``ValueError`` naming the unknown feature and the registry.
    Should be called after the registry is fully populated (i.e. after all
    feature modules have been imported).
    """
    from mqf.features.registry import all_features, is_registered

    for feat_ref in spec.features:
        if not is_registered(feat_ref.name):
            registered = sorted(all_features())
            raise ValueError(
                f"StrategySpec {spec.id!r} references feature {feat_ref.name!r}, "
                f"which is not in the registry.  Registered features: {registered}"
            )

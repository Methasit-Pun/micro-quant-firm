"""StrategySpec YAML loader.

Usage:
    spec = load_spec(Path("specs/reversal_v1.yaml"))
    validate_spec_against_registry(spec)

The loader validates the YAML against all StrategySpec rules at load time.
It does NOT require the feature registry to be populated — that check is
in ``validate_spec_against_registry``, which the CLI calls separately after
importing all feature modules.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from mqf.strategy.spec import StrategySpec


class SpecLoadError(ValueError):
    """Raised when a spec file cannot be parsed or fails validation."""


def load_spec(path: Path) -> StrategySpec:
    """Load and validate a StrategySpec from a YAML file.

    Raises:
        SpecLoadError: If the file does not exist, is not valid YAML, or
                       fails any StrategySpec validation rule.
    """
    if not path.exists():
        raise SpecLoadError(f"Spec file not found: {path}")

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SpecLoadError(f"YAML parse error in {path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise SpecLoadError(f"Expected a YAML mapping at the top level in {path}.")

    try:
        return StrategySpec.model_validate(raw)
    except Exception as exc:
        raise SpecLoadError(f"Spec validation failed for {path}: {exc}") from exc


def load_spec_from_dict(data: dict[str, Any]) -> StrategySpec:
    """Validate a StrategySpec from an already-parsed dictionary."""
    try:
        return StrategySpec.model_validate(data)
    except Exception as exc:
        raise SpecLoadError(f"Spec validation failed: {exc}") from exc

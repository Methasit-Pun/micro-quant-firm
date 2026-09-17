"""YAML config loading, env-var overrides, and Decimal-safe parsing.

Each file in `config/` maps to one field (or group of fields) on `AppConfig`.
`costs.yaml`, `market.yaml`, and `risk.yaml` are the payload for their
matching field directly (no wrapping key); `base.yaml` holds everything else
(`paths`, `store`, `quality`, `universes`) each under its own top-level key;
`sources.yaml` is a mapping of source id -> source entry, wrapped into
`SourcesConfig.sources`.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from mqf.config.schema import AppConfig, QualityWaiver
from mqf.logging import get_logger

logger = get_logger(__name__)

_ENV_PREFIX = "MQF_"
_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_CONFIG_DIR = _REPO_ROOT / "config"


class _DecimalSafeLoader(yaml.SafeLoader):
    """A YAML loader that yields float-looking scalars as `str`.

    Pydantic's `Decimal` coercion from a Python `float` goes through binary
    floating point first (`Decimal(0.00157)` has 50+ garbage digits); coercion
    from `str` parses the decimal text exactly. Since YAML has no native
    `Decimal` tag, every rate/money literal in these files must survive as a
    string until pydantic parses it — so the float resolver is disabled
    entirely rather than trusted per-field.
    """


def _construct_scalar_as_str(loader: yaml.SafeLoader, node: yaml.Node) -> str:
    assert isinstance(node, yaml.ScalarNode)  # float nodes are always scalar
    return loader.construct_scalar(node)


_DecimalSafeLoader.add_constructor("tag:yaml.org,2002:float", _construct_scalar_as_str)


def _load_yaml_file(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        data = yaml.load(f, Loader=_DecimalSafeLoader)
    return data or {}


def _deep_merge(base: dict[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    """Merge `overlay` onto `base`, recursing into nested dicts. `overlay` wins."""
    merged = dict(base)
    for key, value in overlay.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, Mapping):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _env_overrides(environ: Mapping[str, str]) -> dict[str, Any]:
    """Build a nested override dict from `MQF_`-prefixed env vars.

    `MQF_RISK__MAX_POSITION_WEIGHT=0.10` -> `{"risk": {"max_position_weight": "0.10"}}`.
    """
    overrides: dict[str, Any] = {}
    for env_key, raw_value in environ.items():
        if not env_key.startswith(_ENV_PREFIX):
            continue
        path = env_key[len(_ENV_PREFIX) :].lower().split("__")
        if not path or path == [""]:
            continue
        cursor = overrides
        for part in path[:-1]:
            cursor = cursor.setdefault(part, {})
        cursor[path[-1]] = raw_value
    return overrides


def _flatten_for_log(overrides: Mapping[str, Any], prefix: str = "") -> dict[str, str]:
    flat: dict[str, str] = {}
    for key, value in overrides.items():
        full_key = f"{prefix}.{key}" if prefix else key
        if isinstance(value, Mapping):
            flat.update(_flatten_for_log(value, full_key))
        else:
            flat[full_key] = str(value)
    return flat


def load_config(
    path: Path | None = None,
    overrides: Mapping[str, Any] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> AppConfig:
    """Load, merge, and validate all config files into a single `AppConfig`.

    Args:
        path: directory containing `base.yaml`, `costs.yaml`, `market.yaml`,
            `risk.yaml`, `sources.yaml`. Defaults to `<repo_root>/config`.
        overrides: an explicit nested-dict override, applied after env vars
            (mainly for tests; `--config` CLI callers should prefer `path`).
        environ: defaults to `os.environ`; overridable for testing.

    Raises:
        pydantic.ValidationError: on any unknown key or invalid value.
        FileNotFoundError: if a required config file is missing.
    """
    config_dir = path if path is not None else _DEFAULT_CONFIG_DIR
    environ = environ if environ is not None else os.environ

    merged: dict[str, Any] = {}
    merged.update(_load_yaml_file(config_dir / "base.yaml"))
    merged["costs"] = _load_yaml_file(config_dir / "costs.yaml")
    merged["market"] = _load_yaml_file(config_dir / "market.yaml")
    merged["risk"] = _load_yaml_file(config_dir / "risk.yaml")
    merged["sources"] = {"sources": _load_yaml_file(config_dir / "sources.yaml")}

    env_overrides = _env_overrides(environ)
    merged = _deep_merge(merged, env_overrides)

    if overrides:
        merged = _deep_merge(merged, overrides)

    app_config = AppConfig.model_validate(merged)

    active_overrides = _flatten_for_log(env_overrides)
    if overrides:
        active_overrides.update(_flatten_for_log(overrides))
    logger.info(
        "config_loaded",
        config_hash=app_config.config_hash(),
        config_dir=str(config_dir),
        env_overrides=active_overrides,
    )

    return app_config


def load_quality_waivers(path: Path | None = None) -> list[QualityWaiver]:
    """Load `config/quality_waivers.yaml` into typed waiver entries."""
    waivers_path = path if path is not None else _DEFAULT_CONFIG_DIR / "quality_waivers.yaml"
    with waivers_path.open("r", encoding="utf-8") as f:
        raw = yaml.load(f, Loader=_DecimalSafeLoader) or []
    return [QualityWaiver.model_validate(entry) for entry in raw]

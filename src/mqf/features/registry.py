"""Feature registry — maps string names to Feature classes.

Usage
-----
    from mqf.features.registry import register, get_feature, all_features

    @register("mom_12_1")
    class Momentum12m1m:
        ...

    feat = get_feature("mom_12_1")
"""

from __future__ import annotations

from typing import Any

from mqf.features.base import Feature

_REGISTRY: dict[str, type[Any]] = {}


class DuplicateFeatureError(ValueError):
    """Raised when two features register under the same name."""


class UnknownFeatureError(KeyError):
    """Raised when a name is not in the registry."""


def register(name: str) -> Any:
    """Class decorator that registers a feature under ``name``.

    Raises ``DuplicateFeatureError`` at import time if ``name`` is already taken —
    so a clash is caught when the package is loaded, not at runtime.
    """

    def _decorator(cls: type[Any]) -> type[Any]:
        if name in _REGISTRY:
            raise DuplicateFeatureError(
                f"Feature {name!r} already registered by {_REGISTRY[name].__qualname__!r}. "
                "Each feature must have a unique name."
            )
        _REGISTRY[name] = cls
        return cls

    return _decorator


def get_feature(name: str) -> type[Any]:
    """Return the class registered under ``name``.

    Raises ``UnknownFeatureError`` with a helpful message if not found.
    """
    try:
        return _REGISTRY[name]
    except KeyError as exc:
        known = sorted(_REGISTRY)
        raise UnknownFeatureError(
            f"Unknown feature {name!r}. "
            f"Registered features: {known}"
        ) from exc


def instantiate_feature(name: str, params: dict[str, Any] | None = None) -> Feature:
    """Instantiate a registered feature, passing ``params`` to its constructor."""
    cls = get_feature(name)
    if params:
        return cls(**params)  # type: ignore[return-value]
    return cls()  # type: ignore[return-value]


def all_features() -> dict[str, type[Any]]:
    """Return a read-only view of the full registry."""
    return dict(_REGISTRY)


def is_registered(name: str) -> bool:
    """Return True if ``name`` is in the registry."""
    return name in _REGISTRY

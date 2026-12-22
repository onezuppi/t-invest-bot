"""Strategy registry and dynamic loader by name or dotted class path."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Any

from t_invest_bot.strategy.base import AbstractStubStrategy, Strategy


class StrategyRegistry:
    """In-memory registry mapping strategy names to Strategy subclasses."""

    def __init__(self) -> None:
        self._strategies: dict[str, type[Strategy]] = {}

    def register(self, name: str, strategy_cls: type[Strategy]) -> None:
        """Register a Strategy subclass under the given name."""
        if not isinstance(strategy_cls, type) or not issubclass(strategy_cls, Strategy):
            raise TypeError(f"{strategy_cls!r} must be a subclass of Strategy")
        self._strategies[name] = strategy_cls

    def get(self, name: str) -> type[Strategy]:
        """Return the Strategy subclass registered under `name`."""
        if name not in self._strategies:
            available = ", ".join(sorted(self._strategies)) or "<none>"
            raise KeyError(f"Unknown strategy {name!r}. Registered: {available}")
        return self._strategies[name]

    def list_strategies(self) -> list[str]:
        """Return sorted list of registered strategy names."""
        return sorted(self._strategies)

    def load(self, spec: str, **kwargs: Any) -> Strategy:
        """Instantiate a strategy from a registered name or dotted class path."""
        if spec in self._strategies:
            return self._strategies[spec](**kwargs)

        if ":" in spec:
            module_path, attr_name = spec.rsplit(":", 1)
        elif "." in spec:
            module_path, attr_name = spec.rsplit(".", 1)
        else:
            raise KeyError(
                f"Unknown strategy {spec!r}. Pass a registered name or 'module:ClassName'."
            )

        module = importlib.import_module(module_path)
        cls = getattr(module, attr_name)
        if not isinstance(cls, type) or not issubclass(cls, Strategy):
            raise TypeError(f"{spec!r} resolved to {cls!r}, which is not a Strategy subclass")
        return cls(**kwargs)


_DEFAULT_REGISTRY = StrategyRegistry()
_DEFAULT_REGISTRY.register("stub", AbstractStubStrategy)


def get_default_registry() -> StrategyRegistry:
    """Return the global default strategy registry."""
    return _DEFAULT_REGISTRY


def register_strategy(name: str) -> Callable[[type[Strategy]], type[Strategy]]:
    """Class decorator registering a Strategy subclass in the default registry."""

    def decorator(cls: type[Strategy]) -> type[Strategy]:
        _DEFAULT_REGISTRY.register(name, cls)
        return cls

    return decorator


_BUILTIN_MODULES: dict[str, str] = {
    "tsmom_b237": "t_invest_bot.strategy.tsmom_b237",
    "b4_34_none": "t_invest_bot.strategy.b4_34_none",
}


def load_strategy(spec: str, **kwargs: Any) -> Strategy:
    """Load a strategy instance by registered name or dotted class path."""
    mod_path = _BUILTIN_MODULES.get(spec)
    if mod_path is not None and spec not in _DEFAULT_REGISTRY.list_strategies():
        importlib.import_module(mod_path)
    return _DEFAULT_REGISTRY.load(spec, **kwargs)

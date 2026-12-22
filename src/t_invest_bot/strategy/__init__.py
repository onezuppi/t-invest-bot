"""Strategy interfaces and registry."""

from t_invest_bot.strategy.base import AbstractStubStrategy, Strategy
from t_invest_bot.strategy.registry import (
    StrategyRegistry,
    get_default_registry,
    load_strategy,
    register_strategy,
)

__all__ = [
    "AbstractStubStrategy",
    "Strategy",
    "StrategyRegistry",
    "get_default_registry",
    "load_strategy",
    "register_strategy",
]

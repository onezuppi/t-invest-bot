"""Shared strategy/risk bootstrap helpers used by CLI and emulator."""

from __future__ import annotations

from typing import Any

from t_invest_bot.strategy.base import Strategy
from t_invest_bot.strategy.registry import load_strategy


def strategy_kwargs(strategy_name: str, leverage: float) -> dict[str, Any]:
    """Return constructor kwargs supported by `strategy_name`."""
    if strategy_name in ("b4_34_none", "tsmom_b237"):
        return {"leverage": leverage}
    return {}


def auto_max_leverage(leverage: float, max_leverage: float = 0.0) -> float:
    """Compute RiskManager max_leverage cap from requested strategy leverage."""
    if max_leverage > 0.0:
        return max_leverage
    return max(1.0, leverage)


def create_strategy(strategy_name: str, leverage: float = 1.0) -> Strategy:
    """Load and instantiate a strategy with appropriate leverage kwargs."""
    return load_strategy(strategy_name, **strategy_kwargs(strategy_name, leverage))

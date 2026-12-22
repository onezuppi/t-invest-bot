"""Abstract strategy contract and safe placeholder implementation."""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import asdict, is_dataclass

from t_invest_bot.models import Bar, StrategyContext, TargetWeight


class Strategy(ABC):
    """Base interface for all trading strategies."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Unique strategy identifier."""

    @property
    @abstractmethod
    def timeframe(self) -> str:
        """Bar timeframe expected by the strategy (e.g. '1m', '5m', '1h', '1d')."""

    def on_start(self, context: StrategyContext) -> None:
        """Optional hook called once before the first bar is processed."""

    @abstractmethod
    def on_bar(self, bar: Bar, context: StrategyContext) -> TargetWeight | None:
        """Evaluate a new bar and optionally emit a target portfolio weight."""

    def on_stop(self) -> None:
        """Optional hook called during graceful engine shutdown."""

    def config_fingerprint(self) -> str:
        """Deterministic canonical JSON SHA-256 fingerprint of strategy identity and config."""
        cfg = getattr(self, "config", None)
        cfg_val = asdict(cfg) if is_dataclass(cfg) and not isinstance(cfg, type) else None
        payload = {
            "cls": f"{type(self).__module__}.{type(self).__qualname__}",
            "schema_ver": 1,
            "name": self.name,
            "timeframe": self.timeframe,
            "required_bars": getattr(self, "required_bars", 100),
            "config": cfg_val,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:16]


class AbstractStubStrategy(Strategy):
    """Safe no-op placeholder strategy for smoke tests and subclassing."""

    def __init__(self, name: str = "stub", timeframe: str = "1h") -> None:
        self._name = name
        self._timeframe = timeframe

    @property
    def name(self) -> str:
        """Return configured strategy name."""
        return self._name

    @property
    def timeframe(self) -> str:
        """Return configured bar timeframe."""
        return self._timeframe

    def on_bar(self, bar: Bar, context: StrategyContext) -> TargetWeight | None:
        """Return None (no trade signal) by default."""
        return None

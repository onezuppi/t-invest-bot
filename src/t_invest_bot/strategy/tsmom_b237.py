"""Research strategy: B2_37 TSMOM (22/62d, ER 26d >= 0.23, carry_hurdle) strategy for T-Invest."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from t_invest_bot.models import Bar, StrategyContext, TargetWeight
from t_invest_bot.strategy.base import Strategy
from t_invest_bot.strategy.indicators import (
    apply_rebalance_buffer,
    daily_vol_20d,
    efficiency_ratio_days,
    log_return_days,
    tsmom_target,
)
from t_invest_bot.strategy.registry import register_strategy
from t_invest_bot.time_utils import ensure_utc, to_exchange_time


@dataclass(frozen=True, slots=True)
class TsmomB237Config:
    """Parameters for the B2_37 TSMOM_Trend strategy."""

    fast_days: int = 22
    slow_days: int = 62
    er_days: int = 26
    er_thr: float = 0.23
    rebal_hr_msk: int = 16
    vol_target: float = 0.024
    buf: float = 0.25
    carry_hurdle_daily: float = 0.001014
    vol_lookback_hours: int = 20 * 24
    leverage: float = 1.0


@register_strategy("tsmom_b237")
class TsmomB237Strategy(Strategy):
    """Dual-horizon time-series momentum (22d/62d) with ER filter and carry hurdle."""

    def __init__(self, config: TsmomB237Config | None = None, leverage: float | None = None) -> None:
        cfg = config or TsmomB237Config()
        self.config = replace(cfg, leverage=leverage) if leverage is not None else cfg
        self._current_weight = 0.0
        self._last_rebal_date: date | None = None

    @property
    def name(self) -> str:
        """Unique strategy identifier."""
        return "tsmom_b237"

    @property
    def timeframe(self) -> str:
        """Bar timeframe expected by the strategy."""
        return "1h"

    @property
    def required_bars(self) -> int:
        """Minimum 1h bars needed for 62d lookback plus buffer."""
        return max(self.config.slow_days, self.config.er_days, 20) * 24 + 48

    def get_state(self) -> dict[str, object]:
        """Serialize mutable strategy state for persistence across restarts."""
        return {
            "current_weight": self._current_weight,
            "last_rebal_date": self._last_rebal_date.isoformat() if self._last_rebal_date else None,
        }

    def load_state(self, state: dict[str, object]) -> None:
        """Restore persisted strategy state."""
        self._current_weight = float(state.get("current_weight", 0.0))
        raw_d = state.get("last_rebal_date")
        self._last_rebal_date = date.fromisoformat(str(raw_d)) if raw_d else None

    def on_bar(self, bar: Bar, context: StrategyContext) -> TargetWeight | None:
        """Evaluate B2_37 signal at `rebal_hr_msk` using closed 1h bars."""
        bars = [b for b in context.history if b.is_complete]
        if len(bars) < 30:
            return None

        msk_dt = to_exchange_time(bars[-1].timestamp)
        if msk_dt.hour != self.config.rebal_hr_msk or self._last_rebal_date == msk_dt.date():
            return None

        timestamps = [ensure_utc(b.timestamp) for b in bars]
        closes = [float(b.close) for b in bars]

        rf = log_return_days(timestamps, closes, self.config.fast_days)
        rs = log_return_days(timestamps, closes, self.config.slow_days)
        er = efficiency_ratio_days(timestamps, closes, self.config.er_days)
        sig20d = daily_vol_20d(closes, self.config.vol_lookback_hours, timestamps=timestamps)
        if rf is None or rs is None or er is None or sig20d is None:
            return None

        self._last_rebal_date = msk_dt.date()
        sz = min(1.0, self.config.vol_target / (sig20d + 1e-8))
        target = tsmom_target(rf, rs, er, self.config.er_thr, sz)
        if target != 0.0 and abs(rf) / max(self.config.fast_days, 1) <= self.config.carry_hurdle_daily:
            target = 0.0

        self._current_weight = apply_rebalance_buffer(self._current_weight, target, self.config.buf)
        emitted_w = self._current_weight * self.config.leverage
        return TargetWeight(
            instrument_id=context.instrument.uid,
            weight=Decimal(f"{emitted_w:.4f}"),
            reason=f"tsmom_b237 rf={rf:.4f} rs={rs:.4f} er={er:.3f} sig={sig20d:.4f} target={target:.3f}",
            metadata={"rf": round(rf, 6), "rs": round(rs, 6), "er": round(er, 4), "sig20d": round(sig20d, 6)},
        )

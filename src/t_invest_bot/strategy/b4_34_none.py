"""B4_34 (gate_source='none') ORB + TSMOM ensemble strategy for T-Invest."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from statistics import median
from typing import Any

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
class B434NoneConfig:
    """Parameters for B4_34 with gate_source='none'."""

    w_orb: float = 0.79
    w_tsmom: float = 0.63
    leverage: float = 1.0
    orb_start_hr_msk: int = 7
    orb_range_hours: int = 2
    orb_k_buf: float = 0.25
    orb_width_min: float = 0.6
    orb_width_max: float = 1.5
    orb_sma_len: int = 480
    orb_entry_end_hr_msk: int = 19
    orb_vol_target: float = 0.01
    tsmom_fast_days: int = 23
    tsmom_slow_days: int = 72
    tsmom_er_days: int = 20
    tsmom_er_thr: float = 0.35
    tsmom_rebal_hr_msk: int = 10
    tsmom_vol_target: float = 0.015
    tsmom_buf: float = 0.15


@dataclass
class _B434State:
    current_weight: float = 0.0
    orb_date: str | None = None
    or_h: float = -1.0
    or_l: float = 1e18
    or_ready: bool = False
    orb_traded: bool = False
    orb_pos: float = 0.0
    w_hist: list[float] = field(default_factory=list)
    or_built_date: str | None = None
    ts_weight: float = 0.0
    last_ts_rebal_date: str | None = None


@register_strategy("b4_34_none")
class B434NoneStrategy(Strategy):
    """Causal ORB (07-09 MSK) + TSMOM (23/72d, ER>=0.35) ensemble without AI gates."""

    def __init__(self, config: B434NoneConfig | None = None, leverage: float | None = None) -> None:
        cfg = config or B434NoneConfig()
        self.config = replace(cfg, leverage=leverage) if leverage is not None else cfg
        self._st = _B434State()

    @property
    def name(self) -> str:
        """Unique strategy identifier."""
        return "b4_34_none"

    @property
    def timeframe(self) -> str:
        """Bar timeframe expected by the strategy."""
        return "1h"

    @property
    def required_bars(self) -> int:
        """Minimum 1h bars needed for 72d TSMOM + SMA480."""
        return max(self.config.tsmom_slow_days * 24 + 48, self.config.orb_sma_len + 48)

    def get_state(self) -> dict[str, Any]:
        """Serialize mutable strategy state for persistence across restarts."""
        data = asdict(self._st)
        data["w_hist"] = data["w_hist"][-20:]
        return data

    def load_state(self, state: dict[str, Any]) -> None:
        """Restore persisted strategy state."""
        self._st = _B434State(
            current_weight=float(state.get("current_weight", 0.0)),
            orb_date=state.get("orb_date"),
            or_h=float(state.get("or_h", -1.0)),
            or_l=float(state.get("or_l", 1e18)),
            or_ready=bool(state.get("or_ready", False)),
            orb_traded=bool(state.get("orb_traded", False)),
            orb_pos=float(state.get("orb_pos", 0.0)),
            w_hist=[float(x) for x in (state.get("w_hist") or [])],
            or_built_date=state.get("or_built_date"),
            ts_weight=float(state.get("ts_weight", 0.0)),
            last_ts_rebal_date=state.get("last_ts_rebal_date"),
        )

    def on_bar(self, bar: Bar, context: StrategyContext) -> TargetWeight | None:
        """Evaluate ORB + TSMOM legs on each closed 1h bar."""
        bars = [b for b in context.history if b.is_complete]
        if len(bars) < 30:
            return None

        msk_dt = to_exchange_time(bars[-1].timestamp)
        timestamps = [ensure_utc(b.timestamp) for b in bars]
        closes = [float(b.close) for b in bars]
        sig20d = daily_vol_20d(closes, 20 * 24, timestamps=timestamps)

        self._update_orb_leg(bars, closes, msk_dt, sig20d)
        self._update_tsmom_leg(timestamps, closes, msk_dt, sig20d)

        new_w = (self.config.w_orb * self._st.orb_pos + self.config.w_tsmom * self._st.ts_weight) * self.config.leverage
        if abs(new_w - self._st.current_weight) < 1e-6:
            return None

        self._st.current_weight = new_w
        return TargetWeight(
            instrument_id=context.instrument.uid,
            weight=Decimal(f"{new_w:.4f}"),
            reason=f"b4_34_none orb={self._st.orb_pos:.3f} ts={self._st.ts_weight:.3f} lev={self.config.leverage:.2f}",
            metadata={"orb": round(self._st.orb_pos, 4), "tsmom": round(self._st.ts_weight, 4)},
        )

    def _update_orb_leg(self, bars: list[Bar], closes: list[float], msk_dt: datetime, sig20d: float | None) -> None:
        cur_d = msk_dt.date().isoformat()
        hr = msk_dt.hour
        if cur_d != self._st.orb_date:
            self._st.orb_date, self._st.or_h, self._st.or_l = cur_d, -1.0, 1e18
            self._st.or_ready, self._st.orb_traded, self._st.orb_pos = False, False, 0.0

        if hr >= 23:
            self._st.orb_pos = 0.0
            return

        end_hr = self.config.orb_start_hr_msk + self.config.orb_range_hours
        if hr == end_hr and self._st.or_built_date != cur_d:
            or_bars = [
                b for b in bars[-10:]
                if to_exchange_time(b.timestamp).date().isoformat() == cur_d
                and self.config.orb_start_hr_msk <= to_exchange_time(b.timestamp).hour < end_hr
            ]
            if or_bars:
                self._st.or_built_date = cur_d
                self._st.or_h = max(float(b.high) for b in or_bars)
                self._st.or_l = min(float(b.low) for b in or_bars)
                w_pct = (self._st.or_h - self._st.or_l) / max(0.5 * (self._st.or_h + self._st.or_l), 1e-8)
                w_med = median(self._st.w_hist[-20:]) if len(self._st.w_hist) >= 10 else w_pct
                self._st.w_hist.append(w_pct)
                self._st.or_ready = self.config.orb_width_min * w_med <= w_pct <= self.config.orb_width_max * w_med and w_pct >= 0.0020

        if self._st.orb_pos != 0.0:
            mid = 0.5 * (self._st.or_h + self._st.or_l)
            if (self._st.orb_pos > 0 and closes[-1] < mid) or (self._st.orb_pos < 0 and closes[-1] > mid):
                self._st.orb_pos = 0.0

        if self._st.orb_pos == 0.0 and self._st.or_ready and not self._st.orb_traded and end_hr <= hr <= self.config.orb_entry_end_hr_msk:
            rng = self._st.or_h - self._st.or_l
            sz = min(1.5, self.config.orb_vol_target / (sig20d + 1e-8)) if sig20d is not None else 1.0
            sma = sum(closes[-self.config.orb_sma_len :]) / self.config.orb_sma_len if len(closes) >= self.config.orb_sma_len else None
            if sma is not None and closes[-1] > self._st.or_h + self.config.orb_k_buf * rng and closes[-1] > sma:
                self._st.orb_pos, self._st.orb_traded = sz, True
            elif sma is not None and closes[-1] < self._st.or_l - self.config.orb_k_buf * rng and closes[-1] < sma:
                self._st.orb_pos, self._st.orb_traded = -sz, True

    def _update_tsmom_leg(self, timestamps: list[datetime], closes: list[float], msk_dt: datetime, sig20d: float | None) -> None:
        cur_d = msk_dt.date().isoformat()
        if msk_dt.hour != self.config.tsmom_rebal_hr_msk or self._st.last_ts_rebal_date == cur_d:
            return
        rf = log_return_days(timestamps, closes, self.config.tsmom_fast_days)
        rs = log_return_days(timestamps, closes, self.config.tsmom_slow_days)
        er = efficiency_ratio_days(timestamps, closes, self.config.tsmom_er_days)
        if rf is None or rs is None or er is None or sig20d is None:
            return
        self._st.last_ts_rebal_date = cur_d
        sz = min(1.0, self.config.tsmom_vol_target / (sig20d + 1e-8))
        target = tsmom_target(rf, rs, er, self.config.tsmom_er_thr, sz)
        self._st.ts_weight = apply_rebalance_buffer(self._st.ts_weight, target, self.config.tsmom_buf)

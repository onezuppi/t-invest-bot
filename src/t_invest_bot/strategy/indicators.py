"""Shared technical indicators and TSMOM signal helpers."""

from __future__ import annotations

import math
from bisect import bisect_right
from datetime import datetime, timedelta


def price_at_offset(timestamps: list[datetime], closes: list[float], delta: timedelta) -> float | None:
    """Return the latest close at or before `timestamps[-1] - delta`."""
    target_ts = timestamps[-1] - delta
    idx = bisect_right(timestamps, target_ts) - 1
    if idx < 0:
        return None
    return closes[idx]


def log_return_days(timestamps: list[datetime], closes: list[float], days: int) -> float | None:
    """Compute log return over `days` calendar days using timestamp lookup."""
    prev_px = price_at_offset(timestamps, closes, timedelta(days=days))
    if prev_px is None or prev_px <= 0.0 or closes[-1] <= 0.0:
        return None
    return math.log(closes[-1] / prev_px)


def efficiency_ratio_days(timestamps: list[datetime], closes: list[float], days: int) -> float | None:
    """Compute Kaufman Efficiency Ratio over `days` calendar days."""
    start_ts = timestamps[-1] - timedelta(days=days)
    start_px = price_at_offset(timestamps, closes, timedelta(days=days))
    if start_px is None:
        return None

    net_move = abs(closes[-1] - start_px)
    day_delta = timedelta(hours=24)
    path_sum = 0.0
    steps = 0
    for i in range(len(timestamps) - 1, 0, -1):
        if timestamps[i] < start_ts:
            break
        idx_24h = bisect_right(timestamps, timestamps[i] - day_delta) - 1
        if idx_24h >= 0:
            path_sum += abs(closes[i] - closes[idx_24h])
            steps += 1
    if steps == 0:
        return None
    bars_per_day = max(1.0, steps / float(max(1, days)))
    return net_move / (path_sum / bars_per_day + 1e-12)


def daily_vol_20d(closes: list[float], window: int = 20 * 24, timestamps: list[datetime] | None = None) -> float | None:
    """Compute 20-day daily-scaled volatility from 1h log returns."""
    if len(closes) < 20:
        return None
    sub = closes[-(window + 1) :]
    rets = [math.log(sub[i] / sub[i - 1]) for i in range(1, len(sub)) if sub[i - 1] > 0 and sub[i] > 0]
    if len(rets) < 10:
        return None
    mean_r = sum(rets) / len(rets)
    var_r = sum((r - mean_r) ** 2 for r in rets) / (len(rets) - 1)
    bars_per_day = 24.0
    if timestamps is not None and len(timestamps) >= len(sub):
        span_days = max(1.0, (timestamps[-1] - timestamps[-len(sub)]).total_seconds() / 86400.0)
        bars_per_day = max(1.0, len(rets) / span_days)
    return math.sqrt(var_r * bars_per_day)


def tsmom_target(rf: float, rs: float, er: float, er_thr: float, size: float) -> float:
    """Compute raw dual-horizon TSMOM target weight gated by Efficiency Ratio."""
    if er < er_thr:
        return 0.0
    if rf > 0.0 and rs > 0.0:
        return size
    if rf < 0.0 and rs < 0.0:
        return -size
    return 0.0


def apply_rebalance_buffer(current: float, target: float, buf: float) -> float:
    """Update `current` to `target` only on flat/flip or move exceeding `buf`."""
    same_sign = (target > 0.0 and current > 0.0) or (target < 0.0 and current < 0.0)
    if target == 0.0 or current == 0.0 or not same_sign or abs(target - current) > buf:
        return target
    return current

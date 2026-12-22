"""Synthetic bar and order book generation for PaperBroker."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from t_invest_bot.broker.base import BrokerError
from t_invest_bot.models import Bar, InstrumentInfo, OrderBookLevel, OrderBookSnapshot
from t_invest_bot.time_utils import TIMEFRAME_STEP

_BPS_DIVISOR = Decimal("10000")


def synthesize_bars(timeframe: str, lookback_bars: int, price: Decimal) -> list[Bar]:
    """Generate a flat synthetic OHLCV series for paper smoke testing."""
    step = TIMEFRAME_STEP.get(timeframe)
    if step is None:
        raise BrokerError(f"Unsupported timeframe {timeframe!r}")
    step_sec = int(step.total_seconds())
    raw_now = datetime.now(timezone.utc)
    floored = (int(raw_now.timestamp()) // step_sec * step_sec) - step_sec
    now = datetime.fromtimestamp(floored, tz=timezone.utc)
    return [
        Bar(
            timestamp=now - step * (lookback_bars - idx - 1),
            open=price,
            high=price,
            low=price,
            close=price,
            volume=1000,
            is_complete=True,
        )
        for idx in range(lookback_bars)
    ]


def synthesize_orderbook(
    instrument_id: str,
    last_price: Decimal,
    spread_bps: Decimal,
    instrument: InstrumentInfo | None,
    depth: int = 10,
) -> OrderBookSnapshot:
    """Synthesize an order book around `last_price` (spread_bps = half-spread)."""
    half_spread = last_price * (spread_bps / _BPS_DIVISOR)
    tick = instrument.min_price_increment if instrument else Decimal("0.01")
    best_bid = max(tick, last_price - half_spread)
    best_ask = last_price + half_spread

    bids = [OrderBookLevel(price=max(tick, best_bid - tick * i), quantity=100 * (i + 1)) for i in range(max(1, depth))]
    asks = [OrderBookLevel(price=best_ask + tick * i, quantity=100 * (i + 1)) for i in range(max(1, depth))]
    return OrderBookSnapshot(
        instrument_id=instrument_id,
        timestamp=datetime.now(timezone.utc),
        bids=bids,
        asks=asks,
        last_price=last_price,
    )

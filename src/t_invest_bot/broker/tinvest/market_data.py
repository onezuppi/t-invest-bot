"""Chunked candle fetching and order book queries for TInvestBroker."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any

from t_invest_bot.broker.base import BrokerError
from t_invest_bot.broker.tinvest.convert import quotation_to_decimal
from t_invest_bot.models import Bar, OrderBookLevel, OrderBookSnapshot
from t_invest_bot.time_utils import TIMEFRAME_STEP


def fetch_candles(
    client: Any,
    sdk: Any,
    instrument_id: str,
    timeframe: str,
    lookback_bars: int,
) -> list[Bar]:
    """Fetch `lookback_bars` candles using 7-day chunks for intraday intervals."""
    if lookback_bars <= 0:
        return []
    step = TIMEFRAME_STEP.get(timeframe)
    if step is None:
        raise BrokerError(f"Unsupported timeframe {timeframe!r}")

    enum = sdk.CandleInterval
    interval_enum = {
        "1m": enum.CANDLE_INTERVAL_1_MIN,
        "5m": enum.CANDLE_INTERVAL_5_MIN,
        "15m": enum.CANDLE_INTERVAL_15_MIN,
        "1h": enum.CANDLE_INTERVAL_HOUR,
        "1d": enum.CANDLE_INTERVAL_DAY,
    }[timeframe]

    to_dt = datetime.now(timezone.utc)
    from_dt = to_dt - step * max(lookback_bars * 2, lookback_bars + 10)
    chunk_delta = timedelta(days=1) if timeframe in ("1m", "5m", "15m") else (timedelta(days=7) if timeframe == "1h" else timedelta(days=365))

    by_ts: dict[datetime, Bar] = {}
    cur_to = to_dt
    while cur_to > from_dt and len(by_ts) < lookback_bars + 20:
        cur_from = max(from_dt, cur_to - chunk_delta)
        resp = client.market_data.get_candles(
            instrument_id=instrument_id,
            from_=cur_from,
            to=cur_to,
            interval=interval_enum,
        )
        for c in (getattr(resp, "candles", []) or []):
            is_complete = bool(getattr(c, "is_complete", True))
            if not is_complete:
                continue
            by_ts[c.time] = Bar(
                timestamp=c.time,
                open=quotation_to_decimal(c.open),
                high=quotation_to_decimal(c.high),
                low=quotation_to_decimal(c.low),
                close=quotation_to_decimal(c.close),
                volume=int(getattr(c, "volume", 0)),
                is_complete=True,
            )
        cur_to = cur_from

    return [by_ts[ts] for ts in sorted(by_ts)][-lookback_bars:]


def fetch_orderbook(client: Any, instrument_id: str, depth: int) -> OrderBookSnapshot:
    """Fetch live order book depth from MarketDataService."""
    book = client.market_data.get_order_book(instrument_id=instrument_id, depth=depth)
    raw_ts = getattr(book, "orderbook_ts", None) or getattr(book, "last_price_ts", None)
    if raw_ts is None:
        raise BrokerError(f"Missing orderbook timestamp for {instrument_id}")
    ts = raw_ts.replace(tzinfo=timezone.utc) if raw_ts.tzinfo is None else raw_ts
    if (datetime.now(timezone.utc) - ts) > timedelta(minutes=15):
        raise BrokerError(f"Stale orderbook for {instrument_id}: {ts.isoformat()}")
    bids = [OrderBookLevel(price=quotation_to_decimal(b.price), quantity=int(b.quantity)) for b in (getattr(book, "bids", []) or [])]
    asks = [OrderBookLevel(price=quotation_to_decimal(a.price), quantity=int(a.quantity)) for b, a in ((None, x) for x in (getattr(book, "asks", []) or []))]
    last_raw = getattr(book, "last_price", None)
    return OrderBookSnapshot(
        instrument_id=instrument_id,
        timestamp=ts,
        bids=bids,
        asks=asks,
        last_price=quotation_to_decimal(last_raw) if last_raw is not None else None,
    )


def fetch_trading_schedule_open(client: Any, exchange: str, now_utc: datetime, cache: dict[tuple[str, Any], Any]) -> bool | None:
    """Return True/False from cached InstrumentsService.trading_schedules, or None if unavailable."""
    if not exchange or not hasattr(client.instruments, "trading_schedules"):
        return None
    key = (exchange, now_utc.date())
    cached = cache.get(key)
    day = cached[1] if (cached is not None and (time.monotonic() - cached[0]) < 120.0) else None
    if day is None:
        start = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
        resp = client.instruments.trading_schedules(exchange=exchange, from_=start, to=end)
        exchanges = getattr(resp, "exchanges", []) or []
        days = getattr(exchanges[0], "days", []) if exchanges else []
        day = next((d for d in days if getattr(d, "date", None) and d.date.date() == now_utc.date()), None)
        if day is None:
            return None
        cache[key] = (time.monotonic(), day)
    if not getattr(day, "is_trading_day", False):
        return False
    intervals = getattr(day, "intervals", None) or []
    if intervals:
        for raw_iv in intervals:
            iv = getattr(raw_iv, "interval", raw_iv)
            start = getattr(iv, "start_ts", getattr(iv, "start_time", None))
            end = getattr(iv, "end_ts", getattr(iv, "end_time", None))
            if start is not None and end is not None and start <= now_utc <= end:
                return True
        return False
    st, en = getattr(day, "start_time", None), getattr(day, "end_time", None)
    return bool(st and en and st <= now_utc <= en)

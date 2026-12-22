"""Historical OHLCV CSV loader and file hashing for the emulator."""

from __future__ import annotations

import csv
import hashlib
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from t_invest_bot.models import Bar
from t_invest_bot.time_utils import TIMEFRAME_STEP, ensure_utc


def load_bars_from_csv(csv_path: str | Path) -> list[Bar]:
    """Load 1h OHLCV bars from a CSV file (expects timestamps/open/high/low/close/volume)."""
    bars: list[Bar] = []
    with Path(csv_path).open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        ts_col = "timestamps" if reader.fieldnames and "timestamps" in reader.fieldnames else "timestamp"
        for row in reader:
            raw_ts = row[ts_col].strip()
            if raw_ts.endswith("Z"):
                raw_ts = raw_ts[:-1] + "+00:00"
            dt = ensure_utc(datetime.fromisoformat(raw_ts))
            bars.append(
                Bar(
                    timestamp=dt,
                    open=Decimal(row["open"]),
                    high=Decimal(row["high"]),
                    low=Decimal(row["low"]),
                    close=Decimal(row["close"]),
                    volume=int(float(row.get("volume") or 0)),
                    is_complete=True,
                )
            )
    bars.sort(key=lambda b: b.timestamp)
    validate_bars(bars)
    return bars


def validate_bars(bars: list[Bar], timeframe: str | None = None) -> None:
    """Validate strictly increasing timestamps, timeframe granularity, and positive OHLCV bars."""
    prev_ts: datetime | None = None
    min_step = TIMEFRAME_STEP.get(timeframe) if timeframe else None
    for bar in bars:
        if not bar.is_complete:
            raise ValueError(f"Unclosed/partial bar at {bar.timestamp.isoformat()}")
        if prev_ts is not None:
            if bar.timestamp <= prev_ts:
                raise ValueError(f"Duplicate or non-increasing bar timestamp: {bar.timestamp.isoformat()}")
            if min_step is not None and (bar.timestamp - prev_ts) < min_step:
                raise ValueError(f"Bar spacing {bar.timestamp - prev_ts} < timeframe {timeframe}")
        prices = (bar.open, bar.high, bar.low, bar.close)
        if any((not p.is_finite()) or p <= Decimal("0") for p in prices):
            raise ValueError(f"Non-positive or non-finite OHLC price at {bar.timestamp.isoformat()}")
        if bar.low > min(bar.open, bar.close) or bar.high < max(bar.open, bar.close):
            raise ValueError(f"Inconsistent OHLC bounds at {bar.timestamp.isoformat()}")
        if bar.volume < 0:
            raise ValueError(f"Negative volume at {bar.timestamp.isoformat()}")
        prev_ts = bar.timestamp


def file_sha256(path: str | Path) -> str:
    """Return full 64-char SHA-256 hex digest for `path` without storing local paths."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()

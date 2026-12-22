"""Shared timezone utilities and timeframe step mappings."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    EXCHANGE_TZ: timezone | ZoneInfo = ZoneInfo("Europe/Moscow")
except ZoneInfoNotFoundError:
    EXCHANGE_TZ = timezone(timedelta(hours=3))

TIMEFRAME_STEP: dict[str, timedelta] = {
    "1m": timedelta(minutes=1),
    "5m": timedelta(minutes=5),
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
    "1d": timedelta(days=1),
}


def ensure_utc(dt: datetime) -> datetime:
    """Return timezone-aware UTC datetime (attaching UTC if naive)."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_exchange_time(dt: datetime) -> datetime:
    """Convert any datetime (aware or naive-as-UTC) to Moscow exchange time."""
    return ensure_utc(dt).astimezone(EXCHANGE_TZ)

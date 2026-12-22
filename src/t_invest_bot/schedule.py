"""Exchange trading schedules and Russian holiday calendars (2026-2027)."""

from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime, time, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

# Official Russian public holidays where SPB crypto shifts from 07:00 to 10:00 MSK.
# Note: Jan 4, 5, 6, 8 2027 are regular 07:00 MSK sessions on SPB Futures.
SPB_HOLIDAYS_10AM_2026_2027: frozenset[date] = frozenset({
    date(2026, 2, 23), date(2026, 3, 9), date(2026, 5, 1), date(2026, 5, 11),
    date(2026, 6, 12), date(2026, 11, 4), date(2026, 12, 31),
    date(2027, 1, 1), date(2027, 1, 2), date(2027, 1, 3), date(2027, 1, 7),
    date(2027, 2, 23),
    date(2027, 3, 8),
    date(2027, 5, 1), date(2027, 5, 9),
    date(2027, 6, 12),
    date(2027, 11, 4),
})

# Dates when MOEX FORTS has no trading at all in 2026-2027 (includes Dec 31).
MOEX_FORTS_CLOSED_2026_2027: frozenset[date] = frozenset({
    date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 3), date(2026, 1, 4), date(2026, 1, 7),
    date(2026, 5, 9), date(2026, 12, 31),
    date(2027, 1, 1), date(2027, 1, 2), date(2027, 1, 3),
    date(2027, 2, 6),
    date(2027, 3, 20), date(2027, 3, 21),
    date(2027, 4, 17), date(2027, 4, 18),
    date(2027, 5, 1), date(2027, 5, 2), date(2027, 5, 8), date(2027, 5, 9),
    date(2027, 6, 19), date(2027, 6, 20),
    date(2027, 7, 17), date(2027, 7, 18),
    date(2027, 8, 7), date(2027, 8, 8),
    date(2027, 9, 11), date(2027, 9, 12),
    date(2027, 10, 9), date(2027, 10, 10),
    date(2027, 12, 4), date(2027, 12, 5), date(2027, 12, 31),
})

MOEX_FORTS_DSVD_HOLIDAYS_2027: frozenset[date] = frozenset({
    date(2026, 2, 23), date(2026, 3, 9), date(2026, 5, 1), date(2026, 6, 12), date(2026, 11, 4),
    date(2027, 1, 7), date(2027, 2, 23), date(2027, 3, 8), date(2027, 11, 4),
})


def is_exchange_open(
    msk_now: datetime,
    profile: str,
    schedule_start: time | None,
    schedule_end: time,
    allowed_weekdays: tuple[int, ...],
    closed_dates: frozenset[date],
) -> bool:
    """Return True if `msk_now` falls inside the configured exchange session."""
    d = msk_now.date()
    local_time = msk_now.time()
    ext_cal = os.environ.get("TINVEST_SCHEDULE_CALENDAR_PATH")
    if ext_cal:
        try:
            cal = json.loads(Path(ext_cal).read_text(encoding="utf-8"))
            spb_h = frozenset(date.fromisoformat(x) for x in cal.get("spb_holidays_10am", []))
            moex_c = frozenset(date.fromisoformat(x) for x in cal.get("moex_closed", []))
            moex_d = frozenset(date.fromisoformat(x) for x in cal.get("moex_dsvd", []))
            max_y = int(cal.get("max_year", 2028))
        except Exception:
            logger.exception("invalid_external_schedule_calendar path=%s; failing closed", ext_cal)
            return False
    else:
        spb_h, moex_c, moex_d, max_y = SPB_HOLIDAYS_10AM_2026_2027, MOEX_FORTS_CLOSED_2026_2027, MOEX_FORTS_DSVD_HOLIDAYS_2027, 2027

    if profile in ("spb_crypto", "moex_forts") and d.year > max_y:
        logger.error("schedule_calendar_expired date=%s profile=%s; failing closed", d.isoformat(), profile)
        return False

    if profile == "spb_crypto":
        if d in closed_dates:
            return False
        is_wknd_or_hol = msk_now.weekday() >= 5 or d in spb_h
        start = time(10, 0) if is_wknd_or_hol else time(7, 0)
        if schedule_start is not None:
            start = max(start, schedule_start)
        return start <= local_time <= schedule_end

    if profile == "moex_forts":
        if d in closed_dates or d in moex_c:
            return False
        is_wknd, is_hol_dsvd = msk_now.weekday() >= 5, d in moex_d
        start = time(9, 50) if (is_wknd or is_hol_dsvd) else time(9, 0)
        end = min(schedule_end, time(19, 0)) if is_wknd else (min(schedule_end, time(23, 50)) if is_hol_dsvd else schedule_end)
        if schedule_start is not None:
            start = max(start, schedule_start)
        return start <= local_time <= end

    eff_start = schedule_start or time(10, 0)
    session_date = msk_now - timedelta(days=1) if (eff_start > schedule_end and local_time <= schedule_end) else msk_now
    if session_date.date() in closed_dates or session_date.weekday() not in allowed_weekdays:
        return False
    if eff_start <= schedule_end:
        return eff_start <= local_time <= schedule_end
    return local_time >= eff_start or local_time <= schedule_end


def resolve_schedule_override(broker: object, risk_config: object, exchange: str, now_utc: datetime, fail_closed_state: bool) -> bool | None:
    """Resolve live exchange open/closed override (fail-closed for SPB/MOEX when unavailable)."""
    enforce = getattr(risk_config, "enforce_schedule", False)
    profile = getattr(risk_config, "schedule_profile", "")
    try:
        live_open = broker.is_trading_open(exchange, now_utc) if hasattr(broker, "is_trading_open") and enforce else None
    except Exception:
        logger.warning("trading_schedule_rpc_failed exchange=%s; treating as unavailable", exchange, exc_info=True)
        live_open = None
    if live_open is None and fail_closed_state and enforce and profile in ("spb_crypto", "moex_forts") and not os.environ.get("TINVEST_SCHEDULE_CALENDAR_PATH"):
        live_open = False
    if profile in ("spb_crypto", "moex_forts") and live_open is not None:
        return live_open
    return False if live_open is False else None


def schedule_days_remaining(today: date | None = None) -> int:
    """Return remaining days until built-in or external holiday calendar expiry."""
    ref = today or date.today()
    max_y = 2027
    ext_cal = os.environ.get("TINVEST_SCHEDULE_CALENDAR_PATH")
    if ext_cal:
        cal = json.loads(Path(ext_cal).read_text(encoding="utf-8"))
        max_y = int(cal.get("max_year", 2028))
    return (date(max_y, 12, 31) - ref).days

"""Instrument lookup and futures metadata enrichment for TInvestBroker."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any

from t_invest_bot.broker.base import BrokerError
from t_invest_bot.broker.tinvest.convert import map_instrument, quotation_to_decimal
from t_invest_bot.models import InstrumentInfo

_FIGI_PREFIX = "BBG"


def resolve_instrument(client: Any, sdk: Any, ticker: str, class_code: str | None) -> InstrumentInfo:
    """Resolve an InstrumentInfo by FIGI, UID, or ticker/class_code."""
    id_type = sdk.InstrumentIdType
    if "-" in ticker and len(ticker) >= 32:
        resp = client.instruments.get_instrument_by(id_type=id_type.INSTRUMENT_ID_TYPE_UID, id=ticker)
        info = map_instrument(resp.instrument)
    elif len(ticker) == 12 and ticker.isalnum() and ticker.isupper():
        figi_type = getattr(id_type, "INSTRUMENT_ID_TYPE_ID", id_type.INSTRUMENT_ID_TYPE_FIGI)
        resp = client.instruments.get_instrument_by(id_type=figi_type, id=ticker)
        info = map_instrument(resp.instrument)
    elif class_code:
        resp = client.instruments.get_instrument_by(
            id_type=id_type.INSTRUMENT_ID_TYPE_TICKER, id=ticker, class_code=class_code
        )
        info = map_instrument(resp.instrument)
    else:
        found = client.instruments.find_instrument(query=ticker)
        candidates = getattr(found, "instruments", []) or []
        exact = [item for item in candidates if item.ticker == ticker]
        if len(exact) > 1:
            raise BrokerError(f"Ambiguous ticker {ticker!r}: {len(exact)} matches; pass class_code")
        match = exact[0] if exact else (candidates[0] if len(candidates) == 1 else None)
        if match is None:
            raise BrokerError(f"Instrument {ticker!r} not found")
        resp = client.instruments.get_instrument_by(id_type=id_type.INSTRUMENT_ID_TYPE_UID, id=match.uid)
        info = map_instrument(resp.instrument)

    if info.instrument_type == "futures":
        info = refresh_futures_margin(client, sdk, info)
    return info


def refresh_futures_margin(client: Any, sdk: Any, info: InstrumentInfo) -> InstrumentInfo:
    """Refresh `min_price_increment` / `min_price_increment_amount` via GetFuturesMargin/future_by."""
    if info.instrument_type != "futures":
        return info
    if hasattr(client.instruments, "get_futures_margin"):
        try:
            fm = client.instruments.get_futures_margin(instrument_id=info.uid)
        except TypeError:
            fm = client.instruments.get_futures_margin(figi=info.figi)
        inc = quotation_to_decimal(getattr(fm, "min_price_increment", None))
        amt = quotation_to_decimal(getattr(fm, "min_price_increment_amount", None))
        if amt > Decimal("0"):
            return replace(info, min_price_increment=inc or info.min_price_increment, min_price_increment_amount=amt)
    if info.min_price_increment_amount <= Decimal("0") and hasattr(client.instruments, "future_by"):
        fut = client.instruments.future_by(id_type=sdk.InstrumentIdType.INSTRUMENT_ID_TYPE_UID, id=info.uid)
        fut_inst = getattr(fut, "instrument", None)
        amt = quotation_to_decimal(getattr(fut_inst, "min_price_increment_amount", None))
        if amt > Decimal("0"):
            return replace(info, min_price_increment_amount=amt)
    if info.min_price_increment <= Decimal("0") or info.min_price_increment_amount <= Decimal("0"):
        raise BrokerError(f"Missing futures margin metadata for {info.ticker or info.uid}")
    return info

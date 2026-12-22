"""Order max-lots checks, FX rate conversion, and blocked-position lookups."""

from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from typing import Any

from t_invest_bot.broker.base import BrokerError, PreSubmitBrokerError
from t_invest_bot.broker.tinvest.convert import decimal_to_quotation, quotation_to_decimal
from t_invest_bot.models import OrderRequest, OrderSide, OrderType

_FX_TICKERS = {"USD": "USD000UTSTOM", "EUR": "EUR000UTSTOM", "CNY": "CNYRUB_TOM"}


def round_limit_price(limit_price: Decimal, side: OrderSide, min_price_increment: Decimal) -> Decimal:
    """Round `limit_price` conservatively to `min_price_increment` (floor for BUY, ceil for SELL)."""
    px = limit_price
    if min_price_increment > Decimal("0"):
        rounding = ROUND_FLOOR if side == OrderSide.BUY else ROUND_CEILING
        px = (px / min_price_increment).quantize(Decimal("1"), rounding=rounding) * min_price_increment
    if not px.is_finite() or px <= Decimal("0"):
        raise PreSubmitBrokerError(f"Rounded limit_price {px} must be finite and positive")
    return px


def assert_max_lots(client: Any, sdk: Any, account_id: str, request: OrderRequest, price_quotation: Any = None, confirm_margin_trade: bool = False) -> None:
    """Verify requested quantity does not exceed GetMaxLots when supported."""
    if not hasattr(client.orders, "get_max_lots"):
        return
    req_cls = getattr(sdk, "GetMaxLotsRequest", None) or getattr(getattr(sdk, "schemas", None), "GetMaxLotsRequest", None)
    if req_cls:
        req_kw: dict[str, Any] = {"account_id": account_id, "instrument_id": request.instrument_id}
        if price_quotation is not None:
            req_kw["price"] = price_quotation
        resp = client.orders.get_max_lots(req_cls(**req_kw))
    else:
        resp = client.orders.get_max_lots(account_id=account_id, instrument_id=request.instrument_id)
    is_mkt = request.order_type == OrderType.MARKET
    if request.side == OrderSide.BUY:
        lim = getattr(resp, "buy_margin_limits", None) if confirm_margin_trade else getattr(resp, "buy_limits", None)
        field = "buy_max_market_lots" if is_mkt else "buy_max_lots"
        raw = getattr(lim, field, None)
        if raw is None:
            raw = getattr(lim, "buy_max_lots", None)
    else:
        lim = getattr(resp, "sell_margin_limits", None) if confirm_margin_trade else getattr(resp, "sell_limits", None)
        field = "sell_max_market_lots" if is_mkt else "sell_max_lots"
        raw = getattr(lim, field, None)
        if raw is None:
            raw = getattr(lim, "sell_max_lots", None)
    if lim is None or not isinstance(raw, int) or isinstance(raw, bool):
        raise PreSubmitBrokerError(f"Missing GetMaxLots limit for {request.instrument_id}")
    if request.quantity_lots > raw:
        raise PreSubmitBrokerError(f"Requested {request.quantity_lots} lots exceeds GetMaxLots={raw} for {request.instrument_id}")


def fetch_max_order_lots(client: Any, sdk: Any, account_id: str, instrument: Any, ref_price: Decimal, side: OrderSide, order_type: OrderType, confirm_margin_trade: bool, notional_cap_rub: Decimal = Decimal("2000000")) -> int | None:
    """Return single-order lot cap from GetMaxLots (with rounded limit price) and RUB notional cap."""
    fx = fetch_fx_rate(client, (instrument.notional_currency or instrument.currency or "RUB"), "RUB")
    lot_val = instrument.lot_notional(ref_price, fx_rate=fx) if ref_price > Decimal("0") else Decimal("0")
    if lot_val > notional_cap_rub:
        raise PreSubmitBrokerError(f"Single lot notional {lot_val} exceeds notional_cap_rub={notional_cap_rub} for {instrument.uid}")
    cap = int(notional_cap_rub // lot_val) if lot_val > Decimal("0") else None
    if not hasattr(client.orders, "get_max_lots"):
        return cap
    req_cls = getattr(sdk, "GetMaxLotsRequest", None) or getattr(getattr(sdk, "schemas", None), "GetMaxLotsRequest", None)
    price_q = decimal_to_quotation(round_limit_price(ref_price, side, instrument.min_price_increment), sdk.Quotation) if (order_type == OrderType.LIMIT and ref_price > Decimal("0") and hasattr(sdk, "Quotation")) else None
    if req_cls:
        req_kw: dict[str, Any] = {"account_id": account_id, "instrument_id": instrument.uid}
        if price_q is not None: req_kw["price"] = price_q
        resp = client.orders.get_max_lots(req_cls(**req_kw))
    else:
        resp = client.orders.get_max_lots(account_id=account_id, instrument_id=instrument.uid)
    is_mkt = order_type == OrderType.MARKET
    if side == OrderSide.BUY:
        lim = getattr(resp, "buy_margin_limits", None) if confirm_margin_trade else getattr(resp, "buy_limits", None)
        raw = getattr(lim, "buy_max_market_lots" if is_mkt else "buy_max_lots", None)
        if raw is None: raw = getattr(lim, "buy_max_lots", None)
    else:
        lim = getattr(resp, "sell_margin_limits", None) if confirm_margin_trade else getattr(resp, "sell_limits", None)
        raw = getattr(lim, "sell_max_market_lots" if is_mkt else "sell_max_lots", None)
        if raw is None: raw = getattr(lim, "sell_max_lots", None)
    if lim is None or not isinstance(raw, int) or isinstance(raw, bool):
        raise PreSubmitBrokerError(f"Missing GetMaxLots limit for {instrument.uid}")
    return min(cap, raw) if cap is not None else raw


def _to_rub_rate(client: Any, ccy: str) -> Decimal:
    if ccy == "RUB":
        return Decimal("1")
    if ccy in _FX_TICKERS and hasattr(client.instruments, "find_instrument"):
        found = client.instruments.find_instrument(query=_FX_TICKERS[ccy])
        cands = [i for i in (getattr(found, "instruments", []) or []) if getattr(i, "ticker", "") == _FX_TICKERS[ccy]]
        if cands and hasattr(client.market_data, "get_last_prices"):
            prices = getattr(client.market_data.get_last_prices(instrument_id=[cands[0].uid]), "last_prices", []) or []
            if prices:
                rate = quotation_to_decimal(getattr(prices[0], "price", None))
                if rate > Decimal("0"):
                    return rate
    raise BrokerError(f"Cannot fetch RUB FX rate for {ccy}")


def fetch_fx_rate(client: Any, from_currency: str, to_currency: str) -> Decimal:
    """Fetch spot FX rate converting 1 `from_currency` into `to_currency` (direct, inverse, or cross)."""
    src, dst = from_currency.strip().upper(), to_currency.strip().upper()
    if not src or not dst:
        raise BrokerError("FX conversion requires non-empty from_currency and to_currency")
    if src == dst:
        return Decimal("1")
    return _to_rub_rate(client, src) / _to_rub_rate(client, dst)


def fetch_blocked_lots(client: Any, account_id: str) -> dict[str, tuple[int, bool]]:
    """Return (blocked_units, is_futures) per instrument_uid from OperationsService.get_positions."""
    if not hasattr(client.operations, "get_positions"):
        return {}
    pos = client.operations.get_positions(account_id=account_id)
    if getattr(pos, "limits_loading_in_progress", False) is True:
        raise BrokerError("OperationsService.get_positions limits_loading_in_progress=True")
    out: dict[str, tuple[int, bool]] = {}
    for bucket, is_fut in ((getattr(pos, "securities", []) or [], False), (getattr(pos, "futures", []) or [], True)):
        for item in bucket:
            uid = getattr(item, "instrument_uid", "")
            blk = int(getattr(item, "blocked", 0) or 0)
            if uid and blk > 0:
                out[uid] = (blk, is_fut)
    return out


def list_active_stop_orders(client: Any, account_id: str, instrument_id: str | None) -> list[tuple[str, str, str, int]]:
    """Return active stop orders as (stop_order_id, instrument_uid, direction_str, lots)."""
    if not hasattr(client, "stop_orders") or not hasattr(client.stop_orders, "get_stop_orders"):
        return []
    out: list[tuple[str, str, str, int]] = []
    for so in getattr(client.stop_orders.get_stop_orders(account_id=account_id), "stop_orders", []) or []:
        uid = getattr(so, "instrument_uid", "") or getattr(so, "figi", "")
        if instrument_id is None or uid == instrument_id:
            out.append((so.stop_order_id, uid, str(getattr(getattr(so, "direction", ""), "name", getattr(so, "direction", ""))), int(getattr(so, "lots_requested", 0))))
    return out


def cancel_active_stop_orders(client: Any, account_id: str, instrument_id: str | None) -> int:
    """Cancel active stop orders and return count."""
    if not hasattr(client, "stop_orders") or not hasattr(client.stop_orders, "cancel_stop_order"):
        return 0
    cancelled = 0
    for so_id, _, _, _ in list_active_stop_orders(client, account_id, instrument_id):
        client.stop_orders.cancel_stop_order(account_id=account_id, stop_order_id=so_id)
        cancelled += 1
    return cancelled

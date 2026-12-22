"""TInvestBroker facade implementing BrokerAdapter with live safety guards."""

from __future__ import annotations

import os
import time
from contextlib import AbstractContextManager
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Callable

from t_invest_bot.broker.base import BrokerAdapter, BrokerError, OrderNotSentError
from t_invest_bot.broker.tinvest.convert import map_execution_status, map_instrument, quotation_to_decimal
from t_invest_bot.broker.tinvest.instruments import refresh_futures_margin, resolve_instrument
from t_invest_bot.broker.tinvest.limits import cancel_active_stop_orders, fetch_blocked_lots, fetch_fx_rate, fetch_max_order_lots, list_active_stop_orders
from t_invest_bot.broker.tinvest.market_data import fetch_candles, fetch_orderbook, fetch_trading_schedule_open
from t_invest_bot.broker.tinvest.orders import submit_order
from t_invest_bot.broker.tinvest.sdk import load_sdk, open_client
from t_invest_bot.models import AccountState, Bar, InstrumentInfo, OrderBookSnapshot, OrderRequest, OrderResult, OrderSide, OrderType, Position

_INST_CACHE_TTL_SEC = 300.0
_RUB_CASH_ID = "RUB000UTSTOM"


def _map_direction(raw_direction: Any) -> OrderSide:
    name = str(getattr(raw_direction, "name", raw_direction)).upper()
    return OrderSide.BUY if "BUY" in name else OrderSide.SELL


class TInvestBroker(BrokerAdapter):
    """BrokerAdapter backed by the official T-Investments gRPC Python SDK."""

    def __init__(
        self, token: str | None = None, account_id: str | None = None, sandbox: bool = True,
        confirm_live: bool = False, confirm_margin_trade: bool = False,
        client_factory: Callable[[], AbstractContextManager[Any]] | None = None, sdk_module: Any | None = None,
    ) -> None:
        self._token = token or os.environ.get("TINVEST_TOKEN") or ""
        self._account_id, self.sandbox, self.confirm_margin_trade = (account_id or os.environ.get("TINVEST_ACCOUNT_ID") or ""), sandbox, confirm_margin_trade
        self._client_factory, self._sdk, self._sandbox_mod = client_factory, sdk_module, None
        self._instrument_cache: dict[tuple[str, str | None], tuple[float, InstrumentInfo]] = {}
        self._uid_lot_cache: dict[str, InstrumentInfo] = {}
        self._schedule_cache: dict[tuple[str, date], Any] = {}

        if not self.sandbox and (not confirm_live or not self._account_id):
            raise BrokerError("Live mode requires confirm_live=True and an explicit account_id")
        if self._client_factory is None and not self._token:
            raise BrokerError("T-Investments API token is required. Set TINVEST_TOKEN or pass token=...")

    def _get_sdk(self) -> Any:
        if self._sdk is None: self._sdk, self._sandbox_mod = load_sdk()
        return self._sdk

    def _client(self) -> AbstractContextManager[Any]:
        sdk = self._get_sdk()
        if self.sandbox and self._sandbox_mod is None and self._client_factory is None: _, self._sandbox_mod = load_sdk()
        return open_client(self._token, self.sandbox, sdk, self._sandbox_mod, self._client_factory)

    def _resolve_account_id(self, client: Any) -> str:
        if self._account_id: return self._account_id
        if not self.sandbox: raise BrokerError("Live mode cannot auto-select an account_id")
        accounts = getattr(client.users.get_accounts(), "accounts", []) or []
        if len(accounts) == 1: self._account_id = accounts[0].id; return self._account_id
        if len(accounts) > 1: raise BrokerError(f"Multiple sandbox accounts ({len(accounts)}); set TINVEST_ACCOUNT_ID explicitly")
        if hasattr(client, "sandbox"): self._account_id = client.sandbox.open_sandbox_account().account_id; return self._account_id
        raise BrokerError("No T-Investments accounts found for the provided token")

    def get_instrument(self, ticker: str, class_code: str | None = None) -> InstrumentInfo:
        """Resolve InstrumentInfo (refreshing futures margin dynamically)."""
        key = (ticker, class_code)
        now = time.monotonic()
        cached = self._instrument_cache.get(key)
        if cached is not None and (now - cached[0]) < _INST_CACHE_TTL_SEC:
            info = cached[1]
            if info.instrument_type == "futures":
                with self._client() as client: info = refresh_futures_margin(client, self._get_sdk(), info)
                self._instrument_cache[key] = (now, info); self._uid_lot_cache[info.uid] = info
            return info
        with self._client() as client: info = resolve_instrument(client, self._get_sdk(), ticker, class_code)
        self._instrument_cache[key] = (now, info); self._uid_lot_cache[info.uid] = info; return info

    def get_candles(self, instrument_id: str, timeframe: str, lookback_bars: int) -> list[Bar]:
        """Fetch historical/live closed candles from MarketDataService."""
        with self._client() as client: return fetch_candles(client, self._get_sdk(), instrument_id, timeframe, lookback_bars)

    def get_orderbook(self, instrument_id: str, depth: int = 10) -> OrderBookSnapshot:
        """Fetch live order book depth from MarketDataService."""
        with self._client() as client: return fetch_orderbook(client, instrument_id, depth)

    def get_account_state(self) -> AccountState:
        """Fetch portfolio equity, cash, and open positions using canonical `quantity`."""
        with self._client() as client:
            account_id = self._resolve_account_id(client)
            portfolio = client.operations.get_portfolio(account_id=account_id)
            total_amount = getattr(portfolio, "total_amount_portfolio", None)
            if total_amount is None: raise BrokerError("Missing total_amount_portfolio in GetPortfolio response")
            blk_map, positions = fetch_blocked_lots(client, account_id), {}
            for pos in getattr(portfolio, "positions", []) or []:
                # GetPortfolio reports the rouble cash balance as a position; it is cash, not exposure.
                if _RUB_CASH_ID in (getattr(pos, "ticker", ""), getattr(pos, "figi", "")): continue
                uid = getattr(pos, "instrument_uid", "") or resolve_instrument(client, self._get_sdk(), getattr(pos, "figi", ""), None).uid
                qty, frac = self._position_lots(client, pos, uid)
                raw_blk = int(quotation_to_decimal(getattr(pos, "blocked_lots", None)))
                is_fut = getattr(pos, "instrument_type", "") == "futures"
                if uid in blk_map: raw_blk, is_fut = blk_map[uid]
                if qty == 0 and frac == Decimal("0") and raw_blk == 0: continue
                lot_sz = 1 if (raw_blk == 0 or is_fut) else max(1, (self._uid_lot_cache.get(uid) or resolve_instrument(client, self._get_sdk(), uid, None)).lot)
                blk_lots = (raw_blk + lot_sz - 1) // lot_sz if raw_blk > 0 else 0
                positions[uid] = Position(uid, getattr(pos, "ticker", ""), qty, quotation_to_decimal(getattr(pos, "average_position_price", None)), quotation_to_decimal(getattr(pos, "current_price", None)), quotation_to_decimal(getattr(pos, "expected_yield", None)), blk_lots, frac)
            for uid, (raw_blk, is_fut) in blk_map.items():
                if uid not in positions and raw_blk > 0:
                    raise BrokerError(f"Unreconciled blocked position {uid} missing from GetPortfolio")

        return AccountState(
            account_id=account_id, equity=quotation_to_decimal(total_amount),
            cash=quotation_to_decimal(getattr(portfolio, "total_amount_currencies", None)),
            currency=getattr(total_amount, "currency", "rub").upper(), positions=positions,
            daily_pnl=quotation_to_decimal(getattr(portfolio, "daily_yield", None)), timestamp=datetime.now(timezone.utc),
        )

    def get_fx_rate(self, from_currency: str, to_currency: str) -> Decimal | None:
        """Fetch spot FX rate converting `from_currency` into `to_currency`."""
        with self._client() as client: return fetch_fx_rate(client, from_currency, to_currency)

    def is_trading_open(self, exchange: str, now: datetime) -> bool | None:
        if not exchange: return None
        with self._client() as client: return fetch_trading_schedule_open(client, exchange, now, self._schedule_cache)

    def get_max_order_lots(self, instrument: InstrumentInfo, ref_price: Decimal, side: OrderSide, order_type: OrderType) -> int | None:
        with self._client() as client: return fetch_max_order_lots(client, self._get_sdk(), self._resolve_account_id(client), instrument, ref_price, side, order_type, self.confirm_margin_trade)

    def _position_lots(self, client: Any, pos: Any, uid: str) -> tuple[int, Decimal]:
        qty_units = quotation_to_decimal(getattr(pos, "quantity", None))
        if qty_units != Decimal("0"):
            info = self._uid_lot_cache.get(uid) or resolve_instrument(client, self._get_sdk(), uid, None)
            self._uid_lot_cache[uid] = info
            lots_dec = qty_units / Decimal(max(1, info.lot))
            return int(lots_dec), (lots_dec if lots_dec != int(lots_dec) else Decimal("0"))
        return int(quotation_to_decimal(getattr(pos, "quantity_lots", None))), Decimal("0")

    def place_order(self, request: OrderRequest) -> OrderResult:
        """Resolve instrument if needed, verify status, and submit order."""
        with self._client() as client:
            try:
                account_id, info = self._resolve_account_id(client), self._order_instrument(client, request.instrument_id)
            except Exception as exc:
                raise OrderNotSentError(f"Order for {request.instrument_id} was not sent: {exc}") from exc
            return submit_order(client, self._get_sdk(), account_id, request, info, self.sandbox, self.confirm_margin_trade)

    def _order_instrument(self, client: Any, instrument_id: str) -> InstrumentInfo:
        sdk, info = self._get_sdk(), self._uid_lot_cache.get(instrument_id)
        if info is None:
            id_type = getattr(sdk.InstrumentIdType, "INSTRUMENT_ID_TYPE_ID", sdk.InstrumentIdType.INSTRUMENT_ID_TYPE_UID)
            info = map_instrument(client.instruments.get_instrument_by(id_type=id_type, id=instrument_id).instrument)
        info = refresh_futures_margin(client, sdk, info)
        self._uid_lot_cache[info.uid] = info
        return info

    def get_order_state(self, order_id: str, by_request_id: bool = False) -> OrderResult | None:
        """Query current order execution state via OrdersService.get_order_state."""
        with self._client() as client:
            if not hasattr(client.orders, "get_order_state"): return None
            account_id, sdk = self._resolve_account_id(client), self._get_sdk()
            kwargs: dict[str, Any] = {"account_id": account_id, "order_id": order_id}
            if by_request_id:
                id_type_enum = getattr(sdk, "OrderIdType", None) or getattr(getattr(sdk, "schemas", None), "OrderIdType", None)
                if id_type_enum is None: raise BrokerError("SDK OrderIdType is required for request-id order lookup")
                kwargs["order_id_type"] = id_type_enum.ORDER_ID_TYPE_REQUEST
            try: resp = client.orders.get_order_state(**kwargs)
            except Exception as exc:
                if "NOT_FOUND" in str(exc).upper(): return None
                raise
        exec_raw = getattr(resp, "executed_order_price", None)
        return OrderResult(getattr(resp, "order_id", order_id), getattr(resp, "instrument_uid", "") or getattr(resp, "figi", ""), _map_direction(getattr(resp, "direction", "")), int(getattr(resp, "lots_requested", 0)), int(getattr(resp, "lots_executed", 0)), quotation_to_decimal(exec_raw) if exec_raw is not None else None, map_execution_status(getattr(resp, "execution_report_status", None)), str(getattr(resp, "message", "")))

    def get_open_orders(self, instrument_id: str | None = None) -> list[OrderResult]:
        """Return active non-terminal regular and stop orders on the account."""
        with self._client() as client:
            acc = self._resolve_account_id(client)
            orders = getattr(client.orders.get_orders(account_id=acc), "orders", []) or []
            stops = list_active_stop_orders(client, acc, instrument_id)
        out = [OrderResult(so_id, uid, _map_direction(d), lots, 0, None, map_execution_status("NEW"), is_stop=True) for so_id, uid, d, lots in stops]
        for o in orders:
            uid, st = getattr(o, "instrument_uid", "") or getattr(o, "figi", ""), map_execution_status(getattr(o, "execution_report_status", None))
            if (instrument_id is None or uid == instrument_id) and st.value in ("NEW", "PARTIALLY_FILLED"):
                out.append(OrderResult(o.order_id, uid, _map_direction(getattr(o, "direction", "")), int(getattr(o, "lots_requested", 0)), int(getattr(o, "lots_executed", 0)), None, st))
        return out

    def cancel_all_orders(self, instrument_id: str | None = None) -> int:
        """Cancel active regular and stop orders on the account."""
        cancelled = 0
        with self._client() as client:
            acc = self._resolve_account_id(client)
            for order in getattr(client.orders.get_orders(account_id=acc), "orders", []) or []:
                order_inst = getattr(order, "instrument_uid", "") or getattr(order, "figi", "")
                if instrument_id is None or order_inst == instrument_id: client.orders.cancel_order(account_id=acc, order_id=order.order_id); cancelled += 1
            cancelled += cancel_active_stop_orders(client, acc, instrument_id)
        return cancelled

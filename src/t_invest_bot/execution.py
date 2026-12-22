"""Order execution helpers and OS signal handlers for TradingEngine."""

from __future__ import annotations

import logging
import signal
import threading
import time
import uuid
from decimal import Decimal
from typing import Any

from t_invest_bot.broker.base import BrokerAdapter, OrderNotSentError, PreSubmitBrokerError
from t_invest_bot.models import AccountState, InstrumentInfo, OrderRequest, OrderResult, OrderSide, OrderStatus, OrderType

logger = logging.getLogger(__name__)


def compute_current_weight(account: AccountState, instrument: InstrumentInfo, ref_price: Decimal, fx_rate: Decimal = Decimal("1"), broker: BrokerAdapter | None = None) -> Decimal:
    """Compute current signed portfolio weight for `instrument`."""
    if account.equity <= Decimal("0"): return Decimal("0")
    pos = account.positions.get(instrument.uid)
    if pos is None or pos.quantity_lots == 0: return Decimal("0")
    rate = resolve_fx_rate(broker, instrument, account) if broker is not None else fx_rate
    return (Decimal(pos.quantity_lots) * instrument.lot_notional(ref_price, fx_rate=rate)) / account.equity

def resolve_fx_rate(broker: BrokerAdapter, instrument: InstrumentInfo, account: AccountState) -> Decimal:
    src = (instrument.notional_currency or instrument.currency or account.currency).strip().upper()
    dst = (account.currency or src).strip().upper()
    if not src or not dst: raise ValueError(f"Missing currency for FX rate resolution on {instrument.ticker}")
    if src == dst: return Decimal("1")
    rate = broker.get_fx_rate(src, dst)
    if rate is None or rate <= Decimal("0"): raise ValueError(f"Missing FX rate from {src} to {dst} for {instrument.ticker}")
    return rate


def _chunk_limit(broker: BrokerAdapter, inst: InstrumentInfo, price: Decimal, side: OrderSide, order_type: OrderType) -> int | None:
    if not hasattr(broker, "get_max_order_lots"): return None
    mc = broker.get_max_order_lots(inst, price, side, order_type)
    if isinstance(mc, int) and not isinstance(mc, bool):
        if mc <= 0: raise PreSubmitBrokerError(f"Broker max_order_lots={mc} disallows order for {inst.uid}")
        return mc
    return None


def _check_budget(deadline: float | None, stop_event: Any, msg: str) -> None:
    if (stop_event is not None and stop_event.is_set()) or (deadline is not None and time.monotonic() >= deadline): raise OrderNotSentError(msg)


def _wait_or_stop(seconds: float, deadline: float | None, stop_event: Any) -> bool:
    if (stop_event is not None and stop_event.is_set()) or (deadline is not None and time.monotonic() >= deadline): return False
    if stop_event is not None: return not stop_event.wait(timeout=max(0.0, min(seconds, (deadline - time.monotonic()) if deadline is not None else seconds)))
    time.sleep(max(0.0, min(seconds, (deadline - time.monotonic()) if deadline is not None else seconds)))
    return deadline is None or time.monotonic() < deadline


def poll_expected_lots(broker: BrokerAdapter, uid: str, expected_lots: int, attempts: int = 10, poll_interval: float = 0.1, deadline: float | None = None, stop_event: Any = None) -> AccountState | None:
    """Bounded poll of get_account_state() until `uid` position equals `expected_lots`."""
    deadline = deadline if deadline is not None else (time.monotonic() + 20.0)
    for _ in range(attempts):
        if (stop_event is not None and stop_event.is_set()) or time.monotonic() >= deadline: return None
        st = broker.get_account_state(); cur = st.positions.get(uid)
        if (cur.quantity_lots if cur else 0) == expected_lots: return st
        if not _wait_or_stop(poll_interval, deadline, stop_event): return None
    return None


def rebalance_to_weight(
    broker: BrokerAdapter, instrument: InstrumentInfo, account: AccountState, ref_price: Decimal,
    target_weight: Decimal, order_type: OrderType, client_order_id: str = "", verify_fill: bool = False, on_cid: Any = None, stop_event: Any = None,
) -> OrderResult | None:
    """Submit delta order(s) (chunked when broker caps single-order lots) toward `target_weight`."""
    if ref_price <= Decimal("0") or account.equity <= Decimal("0"):
        return None
    fx_rate = resolve_fx_rate(broker, instrument, account)
    lot_notional = instrument.lot_notional(ref_price, fx_rate=fx_rate)
    if lot_notional <= Decimal("0"):
        return None

    pos = account.positions.get(instrument.uid)
    if pos is not None and pos.fractional_qty != Decimal("0"):
        raise RuntimeError(f"Fractional position {pos.fractional_qty} for {instrument.uid} requires manual reconciliation")
    current_lots = pos.quantity_lots if pos else 0
    if pos is not None and pos.blocked_lots > 0 and current_lots == 0:
        raise RuntimeError(f"Unreconciled blocked_lots={pos.blocked_lots} with quantity_lots=0 for {instrument.uid}")
    target_lots = int((account.equity * target_weight) / lot_notional)
    delta_lots = target_lots - current_lots
    if pos is not None and pos.blocked_lots > 0:
        if current_lots > 0 and delta_lots < 0:
            delta_lots = -min(abs(delta_lots), max(0, current_lots - pos.blocked_lots))
        elif current_lots < 0 and delta_lots > 0:
            delta_lots = min(delta_lots, max(0, abs(current_lots) - pos.blocked_lots))
    if delta_lots == 0:
        return None

    side = OrderSide.BUY if delta_lots > 0 else OrderSide.SELL
    if not instrument.short_enabled_flag and side == OrderSide.SELL and (current_lots + delta_lots) < 0: raise PreSubmitBrokerError(f"Short selling disabled for {instrument.uid}")
    remaining, last_res, cur_lots, deadline = abs(delta_lots), None, current_lots, time.monotonic() + 20.0
    _check_budget(deadline, stop_event, "Rebalance stopped/timed out before order submit")
    max_chunk = _chunk_limit(broker, instrument, ref_price, side, order_type)
    while remaining > 0:
        _check_budget(deadline, stop_event, "Rebalance stopped/timed out before chunk submit")
        chunk = min(remaining, max_chunk) if max_chunk is not None else remaining
        cid = client_order_id if (last_res is None and client_order_id) else str(uuid.uuid4())
        if on_cid is not None: on_cid(cid, cur_lots)
        _check_budget(deadline, stop_event, "Rebalance stopped/timed out before chunk submit")
        req = OrderRequest(instrument_id=instrument.uid, side=side, quantity_lots=chunk, order_type=order_type, limit_price=ref_price if order_type == OrderType.LIMIT else None, client_order_id=cid)
        last_res = broker.place_order(req)
        logger.info("order_placed order_id=%s side=%s lots=%s status=%s price=%s", last_res.order_id, last_res.side.value, last_res.requested_lots, last_res.status.value, last_res.executed_price)
        if last_res.status in (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED, OrderStatus.UNKNOWN): return last_res
        exec_lots = getattr(last_res, "executed_lots", 0)
        if exec_lots > 0:
            exp = cur_lots + (exec_lots if side == OrderSide.BUY else -exec_lots)
            if verify_fill and poll_expected_lots(broker, instrument.uid, exp, deadline=deadline, stop_event=stop_event) is None:
                raise RuntimeError(f"Stale GetPortfolio after {last_res.status.value} order {last_res.order_id}: expected {exp} lots")
            cur_lots = exp
        if last_res.status in (OrderStatus.CANCELLED, OrderStatus.REJECTED): return last_res
        remaining -= chunk
    return last_res


def liquidate_all_positions(
    broker: BrokerAdapter, account: AccountState, max_attempts: int = 10, poll_interval: float = 0.05,
    on_cid: Any = None, deadline: float | None = None, stop_event: Any = None, instrument_id: str | None = None,
) -> OrderResult | None:
    """Close open positions with MARKET orders and verify the result is flat.

    Only `instrument_id` is closed when given; otherwise every position on the account is closed.
    """
    last_result, current = None, account
    deadline = deadline if deadline is not None else (time.monotonic() + 20.0)
    is_open = lambda p: (instrument_id is None or p.instrument_id == instrument_id) and (p.quantity_lots != 0 or p.fractional_qty != Decimal("0") or p.blocked_lots > 0)
    for _ in range(max_attempts):
        open_pos = [(uid, p) for uid, p in current.positions.items() if is_open(p)]
        if not open_pos: return last_result
        if (stop_event is not None and stop_event.is_set()) or time.monotonic() >= deadline:
            raise RuntimeError("Emergency liquidation timed out/stopped; manual reconciliation required")
        verified: AccountState | None = None
        for uid, pos in open_pos:
            if pos.blocked_lots > 0 or pos.fractional_qty != Decimal("0"): raise RuntimeError(f"Cannot liquidate {uid}: blocked={pos.blocked_lots} fractional={pos.fractional_qty}; manual reconciliation required")
            _check_budget(deadline, stop_event, "Emergency liquidation timed out/stopped; manual reconciliation required")
            if broker.get_open_orders(uid): raise RuntimeError(f"Open orders still active for {uid} before emergency liquidation")
            prev_lots, side = pos.quantity_lots, (OrderSide.SELL if pos.quantity_lots > 0 else OrderSide.BUY)
            _check_budget(deadline, stop_event, "Emergency liquidation timed out/stopped; manual reconciliation required")
            inst_info = broker.get_instrument(uid) if hasattr(broker, "get_instrument") else None
            max_chunk = _chunk_limit(broker, inst_info, pos.current_price, side, OrderType.MARKET) if inst_info else None
            send_lots, cid = min(abs(prev_lots), max_chunk) if max_chunk is not None else abs(prev_lots), str(uuid.uuid4())
            _check_budget(deadline, stop_event, "Emergency liquidation timed out/stopped before order submit")
            if on_cid is not None: on_cid(cid, prev_lots)
            _check_budget(deadline, stop_event, "Emergency liquidation timed out/stopped before order submit")
            last_result = broker.place_order(OrderRequest(uid, side, send_lots, OrderType.MARKET, client_order_id=cid))
            logger.info("emergency_close uid=%s side=%s lots=%s status=%s", uid, side.value, send_lots, last_result.status.value)
            for _poll in range(10):
                if last_result.status in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED, OrderStatus.UNKNOWN): break
                if not _wait_or_stop(poll_interval, deadline, stop_event): break
                polled = broker.get_order_state(last_result.order_id) or broker.get_order_state(cid, by_request_id=True)
                if polled is not None: last_result = polled
            if last_result.status == OrderStatus.UNKNOWN or (last_result.status in (OrderStatus.CANCELLED, OrderStatus.REJECTED) and last_result.executed_lots == 0):
                raise RuntimeError(f"Emergency liquidation {last_result.status.value} for {uid}: {last_result.message}")
            if last_result.status in (OrderStatus.NEW, OrderStatus.PARTIALLY_FILLED):
                broker.cancel_all_orders(uid)
                for _c in range(10):
                    if (stop_event is not None and stop_event.is_set()) or time.monotonic() >= deadline: break
                    polled = broker.get_order_state(last_result.order_id) or broker.get_order_state(cid, by_request_id=True)
                    if polled is not None: last_result = polled
                    if last_result.status in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED): break
                    if not _wait_or_stop(poll_interval, deadline, stop_event): break
                if last_result.status not in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED) or broker.get_open_orders(uid):
                    raise RuntimeError(f"Emergency order {last_result.order_id} did not reach terminal state for {uid}")
            if last_result.executed_lots > 0:
                exp = prev_lots + (last_result.executed_lots if side == OrderSide.BUY else -last_result.executed_lots)
                verified = poll_expected_lots(broker, uid, exp, poll_interval=poll_interval, deadline=deadline, stop_event=stop_event)
                if verified is None:
                    raise RuntimeError(f"Stale GetPortfolio after emergency close {last_result.order_id}: expected {exp} lots")
                current = verified
        if verified is None: current = broker.get_account_state()
        for uid, pos in open_pos:
            now_pos = current.positions.get(uid)
            if now_pos and now_pos.quantity_lots * pos.quantity_lots < 0:
                raise RuntimeError(f"Emergency liquidation flipped position sign for {uid}")
        if not any(is_open(p) for p in current.positions.values()): return last_result
        if not _wait_or_stop(0.1, deadline, stop_event): break
    remaining = [p.instrument_id for p in current.positions.values() if is_open(p)]
    raise RuntimeError(f"Emergency liquidation incomplete; open positions remain: {remaining}")


def install_signal_handlers(stop_cb: Any) -> dict[int, Any]:
    """Install SIGINT/SIGTERM handlers on the main thread."""
    if threading.current_thread() is not threading.main_thread():
        return {}
    previous: dict[int, Any] = {}
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None: previous[sig] = signal.getsignal(sig); signal.signal(sig, lambda _s, _f: stop_cb())
    return previous
def restore_signal_handlers(previous: dict[int, Any]) -> None:
    """Restore previously installed OS signal handlers."""
    if threading.current_thread() is not threading.main_thread():
        return
    for sig, handler in previous.items():
        signal.signal(sig, handler)

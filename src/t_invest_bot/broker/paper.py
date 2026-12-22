"""Local paper-trading broker with spread, slippage, and overnight carry simulation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from t_invest_bot.broker.base import BrokerAdapter, BrokerError
from t_invest_bot.broker.paper_ledger import PaperLedger
from t_invest_bot.broker.paper_market import synthesize_bars, synthesize_orderbook
from t_invest_bot.models import AccountState, Bar, InstrumentInfo, OrderBookSnapshot, OrderRequest, OrderResult, OrderSide, OrderStatus, OrderType, is_futures_class_code
from t_invest_bot.time_utils import to_exchange_time

_BPS_DIVISOR = Decimal("10000")


@dataclass(frozen=True, slots=True)
class PaperBrokerConfig:
    """Simulation parameters for PaperBroker."""

    account_id: str = "paper-account"
    initial_cash: Decimal = Decimal("1000000")
    currency: str = "RUB"
    spread_bps: Decimal = Decimal("5")
    slippage_bps: Decimal = Decimal("2")
    overnight_carry_bps: Decimal = Decimal("3")
    default_price: Decimal = Decimal("100")
    spot_equivalent_futures: bool = False

    def __post_init__(self) -> None:
        if self.initial_cash <= Decimal("0") or self.default_price <= Decimal("0"): raise ValueError("initial_cash and default_price must be > 0")
        if min(self.spread_bps, self.slippage_bps, self.overnight_carry_bps) < Decimal("0"): raise ValueError("bps parameters must be >= 0")


class PaperBroker(BrokerAdapter):
    """In-memory dry-run broker for strategy validation and local testing."""

    def __init__(self, config: PaperBrokerConfig | None = None) -> None:
        self.config = config or PaperBrokerConfig()
        self._ledger = PaperLedger(self.config.account_id, self.config.initial_cash, self.config.currency)
        self._instruments_by_key: dict[str, InstrumentInfo] = {}
        self._instruments_by_uid: dict[str, InstrumentInfo] = {}
        self._ticker_classes: dict[str, set[str]] = {}
        self._bars: dict[str, list[Bar]] = {}
        self._active_orders: dict[str, OrderRequest] = {}
        self._terminal_orders: dict[str, OrderResult] = {}
        self._last_carry_date: dict[str, date] = {}

    def register_instrument(self, instrument: InstrumentInfo) -> None:
        """Register instrument metadata for lookup by ticker, figi, or uid."""
        self._instruments_by_uid[instrument.uid] = instrument
        self._instruments_by_key[instrument.uid] = instrument
        if instrument.figi:
            self._instruments_by_key[instrument.figi] = instrument
        self._instruments_by_key[f"{instrument.ticker}:{instrument.class_code}"] = instrument
        self._ticker_classes.setdefault(instrument.ticker, set()).add(instrument.class_code)
        if len(self._ticker_classes[instrument.ticker]) == 1:
            self._instruments_by_key[instrument.ticker] = instrument
        else:
            self._instruments_by_key.pop(instrument.ticker, None)

    def seed_bars(self, instrument_id: str, bars: list[Bar]) -> None:
        """Replace historical bars for an instrument."""
        self._bars[instrument_id] = list(bars)
        if bars:
            self._last_carry_date[instrument_id] = to_exchange_time(bars[-1].timestamp).date()

    def push_bar(self, instrument_id: str, bar: Bar) -> None:
        """Append a new bar, apply overnight carry on new MSK day, and match resting orders."""
        bar_day = to_exchange_time(bar.timestamp).date()
        prev_day = self._last_carry_date.get(instrument_id)
        if prev_day is not None and bar_day > prev_day:
            self._ledger.account_state(self._latest_price, self._lot_size, now=bar.timestamp)
            self.apply_overnight_carry(days=(bar_day - prev_day).days, instrument_id=instrument_id)
        self._last_carry_date[instrument_id] = bar_day
        self._bars.setdefault(instrument_id, []).append(bar)
        self._match_resting_orders(instrument_id)

    def get_instrument(self, ticker: str, class_code: str | None = None) -> InstrumentInfo:
        """Return registered instrument or synthesize a default paper instrument."""
        if class_code is not None:
            if f"{ticker}:{class_code}" in self._instruments_by_key: return self._instruments_by_key[f"{ticker}:{class_code}"]
            direct = self._instruments_by_uid.get(ticker) or self._instruments_by_key.get(ticker)
            if direct is not None:
                if direct.class_code == class_code: return direct
                if ticker in (direct.uid, direct.figi): raise BrokerError(f"Instrument {ticker!r} belongs to {direct.class_code}, not {class_code}")
            if is_futures_class_code(class_code) and not self.config.spot_equivalent_futures:
                raise BrokerError("PaperBroker does not model futures without spot_equivalent_futures=True")
        elif len(self._ticker_classes.get(ticker, set())) > 1: raise BrokerError(f"Ambiguous ticker {ticker!r}: pass class_code")
        elif ticker in self._instruments_by_key: return self._instruments_by_key[ticker]
        uid_suffix = f"{ticker}:{class_code}" if class_code else ticker
        info = InstrumentInfo(
            uid=f"paper-{uid_suffix}", figi=f"PAPER_{uid_suffix}", ticker=ticker, class_code=class_code or "PAPER",
            name=f"Paper {ticker}", currency=self.config.currency, lot=1, min_price_increment=Decimal("0.01"), instrument_type="paper",
        )
        self.register_instrument(info)
        return info

    def get_candles(self, instrument_id: str, timeframe: str, lookback_bars: int) -> list[Bar]:
        """Return seeded bars or synthesize a flat series if none exist."""
        if lookback_bars <= 0: return []
        bars = self._bars.get(instrument_id)
        if bars: return list(bars[-lookback_bars:])
        synthetic = synthesize_bars(timeframe, lookback_bars, self.config.default_price)
        self._bars[instrument_id] = synthetic; return list(synthetic)

    def get_orderbook(self, instrument_id: str, depth: int = 10) -> OrderBookSnapshot:
        """Synthesize an order book around the latest bar close price."""
        return synthesize_orderbook(
            instrument_id=instrument_id,
            last_price=self._latest_price(instrument_id),
            spread_bps=self.config.spread_bps,
            instrument=self._instruments_by_uid.get(instrument_id),
            depth=depth,
        )

    def get_account_state(self) -> AccountState:
        """Compute current account equity, cash, positions, and daily PnL."""
        now = max((b[-1].timestamp for b in self._bars.values() if b), default=None)
        return self._ledger.account_state(self._latest_price, self._lot_size, now=now)

    def place_order(self, request: OrderRequest) -> OrderResult:
        """Simulate immediate fill for MARKET orders or fillable LIMIT orders."""
        inst = self._instruments_by_uid.get(request.instrument_id)
        if inst is not None and inst.instrument_type == "futures":
            raise BrokerError("PaperBroker requires spot-equivalent InstrumentInfo (not futures metadata)")
        order_id = request.client_order_id or str(uuid.uuid4())
        if request.client_order_id and request.client_order_id in self._terminal_orders:
            return self._terminal_orders[request.client_order_id]
        if request.client_order_id and request.client_order_id in self._active_orders:
            active = self._active_orders[request.client_order_id]
            return OrderResult(request.client_order_id, active.instrument_id, active.side, active.quantity_lots, 0, None, OrderStatus.NEW, "Limit order resting on paper book")

        book = self.get_orderbook(request.instrument_id, depth=1)
        ref_price = (book.best_ask if request.side == OrderSide.BUY else book.best_bid) or self._latest_price(request.instrument_id)
        fill_price = self._with_slippage(ref_price, request.side)

        if request.order_type == OrderType.LIMIT:
            assert request.limit_price is not None
            can_fill = fill_price <= request.limit_price if request.side == OrderSide.BUY else fill_price >= request.limit_price
            if not can_fill:
                self._active_orders[order_id] = request
                return OrderResult(order_id, request.instrument_id, request.side, request.quantity_lots, 0, None, OrderStatus.NEW, "Limit order resting on paper book")

        target_inst = inst or InstrumentInfo(uid=request.instrument_id, figi="", ticker=request.instrument_id, class_code="PAPER")
        self._ledger.apply_fill(target_inst, request.side, request.quantity_lots, fill_price)
        res = OrderResult(order_id, request.instrument_id, request.side, request.quantity_lots, request.quantity_lots, fill_price, OrderStatus.FILLED, "Filled on paper broker")
        if request.client_order_id:
            self._terminal_orders[request.client_order_id] = res
        return res

    def cancel_all_orders(self, instrument_id: str | None = None) -> int:
        """Cancel resting paper limit orders and record CANCELLED terminal state."""
        to_remove = [oid for oid, req in self._active_orders.items() if instrument_id is None or req.instrument_id == instrument_id]
        for oid in to_remove:
            req = self._active_orders.pop(oid)
            self._terminal_orders[oid] = OrderResult(oid, req.instrument_id, req.side, req.quantity_lots, 0, None, OrderStatus.CANCELLED, "Cancelled on paper broker")
        return len(to_remove)

    def get_open_orders(self, instrument_id: str | None = None) -> list[OrderResult]:
        """Return active resting limit orders."""
        return [OrderResult(oid, r.instrument_id, r.side, r.quantity_lots, 0, None, OrderStatus.NEW, "Resting") for oid, r in self._active_orders.items() if instrument_id is None or r.instrument_id == instrument_id]

    def get_order_state(self, order_id: str, by_request_id: bool = False) -> OrderResult | None:
        """Return terminal or active paper order state by `order_id`."""
        if order_id in self._terminal_orders: return self._terminal_orders[order_id]
        req = self._active_orders.get(order_id)
        return OrderResult(order_id, req.instrument_id, req.side, req.quantity_lots, 0, None, OrderStatus.NEW, "Resting") if req else None

    def apply_overnight_carry(self, days: int = 1, instrument_id: str | None = None) -> Decimal:
        """Deduct simulated overnight carry cost on open notional exposure."""
        return self._ledger.apply_overnight_carry(days, self.config.overnight_carry_bps, self._latest_price, self._lot_size, instrument_id=instrument_id)

    def _with_slippage(self, ref_price: Decimal, side: OrderSide) -> Decimal:
        slip = self.config.slippage_bps / _BPS_DIVISOR
        return ref_price * (Decimal("1") + slip if side == OrderSide.BUY else Decimal("1") - slip)

    def _match_resting_orders(self, instrument_id: str) -> None:
        bars = self._bars.get(instrument_id)
        book = self.get_orderbook(instrument_id, depth=1)
        for oid in [k for k, v in self._active_orders.items() if v.instrument_id == instrument_id]:
            req = self._active_orders[oid]
            if req.limit_price is None:
                continue
            ref = (bars[-1].low if req.side == OrderSide.BUY else bars[-1].high) if bars else ((book.best_ask if req.side == OrderSide.BUY else book.best_bid) or self._latest_price(instrument_id))
            fill_px = self._with_slippage(ref, req.side)
            can_fill = fill_px <= req.limit_price if req.side == OrderSide.BUY else fill_px >= req.limit_price
            if can_fill:
                inst = self._instruments_by_uid.get(instrument_id) or InstrumentInfo(uid=instrument_id, figi="", ticker=instrument_id, class_code="PAPER")
                self._ledger.apply_fill(inst, req.side, req.quantity_lots, fill_px)
                self._terminal_orders[oid] = OrderResult(oid, instrument_id, req.side, req.quantity_lots, req.quantity_lots, fill_px, OrderStatus.FILLED, "Filled on paper book")
                del self._active_orders[oid]

    def _latest_price(self, instrument_id: str) -> Decimal:
        bars = self._bars.get(instrument_id); return bars[-1].close if bars else self.config.default_price

    def _lot_size(self, instrument_id: str) -> int:
        info = self._instruments_by_uid.get(instrument_id); return info.lot if info else 1

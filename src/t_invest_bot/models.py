"""Domain models for market data, accounts, orders, and strategy signals."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any
import uuid


class OrderSide(str, Enum):
    """Order direction."""
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    """Order execution type."""
    MARKET = "MARKET"
    LIMIT = "LIMIT"


class OrderStatus(str, Enum):
    """Normalized order lifecycle status."""
    NEW = "NEW"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class Bar:
    """Single OHLCV candlestick bar."""
    timestamp: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    is_complete: bool = True


@dataclass(frozen=True, slots=True)
class OrderBookLevel:
    """Single price level in an order book."""
    price: Decimal
    quantity: int


@dataclass(frozen=True, slots=True)
class OrderBookSnapshot:
    """Order book snapshot with convenience spread metrics."""
    instrument_id: str
    timestamp: datetime
    bids: list[OrderBookLevel] = field(default_factory=list)
    asks: list[OrderBookLevel] = field(default_factory=list)
    last_price: Decimal | None = None

    @property
    def best_bid(self) -> Decimal | None:
        return self.bids[0].price if self.bids else None

    @property
    def best_ask(self) -> Decimal | None:
        return self.asks[0].price if self.asks else None

    @property
    def mid_price(self) -> Decimal | None:
        if self.best_bid is not None and self.best_ask is not None:
            return (self.best_bid + self.best_ask) / Decimal("2")
        return self.last_price

    @property
    def spread_bps(self) -> Decimal | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        mid = self.mid_price
        if mid is None or mid <= Decimal("0"):
            return None
        return ((self.best_ask - self.best_bid) / mid) * Decimal("10000")

@dataclass(frozen=True, slots=True)
class InstrumentInfo:
    """Metadata describing a tradable instrument."""

    uid: str
    figi: str
    ticker: str
    class_code: str
    name: str = ""
    currency: str = "RUB"
    lot: int = 1
    min_price_increment: Decimal = Decimal("0.01")
    min_price_increment_amount: Decimal = Decimal("0")
    instrument_type: str = ""
    api_trade_available_flag: bool = True
    buy_available_flag: bool = True
    sell_available_flag: bool = True
    short_enabled_flag: bool = True
    notional_currency: str = ""
    exchange: str = ""
    def lot_notional(self, price: Decimal, fx_rate: Decimal = Decimal("1")) -> Decimal:
        """Return monetary value of 1 lot at `price` converted by `fx_rate`."""
        if fx_rate <= Decimal("0"):
            raise ValueError("fx_rate must be positive")
        if self.instrument_type in ("bond", "currency"):
            raise ValueError(f"Unsupported instrument_type {self.instrument_type!r} for lot_notional")
        if self.instrument_type == "futures":
            if self.min_price_increment_amount <= Decimal("0") or self.min_price_increment <= Decimal("0"):
                raise ValueError("Futures lot_notional requires positive min_price_increment and min_price_increment_amount")
            return ((price / self.min_price_increment) * self.min_price_increment_amount) * fx_rate
        if self.min_price_increment_amount > Decimal("0") and self.min_price_increment > Decimal("0"):
            return ((price / self.min_price_increment) * self.min_price_increment_amount * Decimal(self.lot)) * fx_rate
        return price * Decimal(self.lot) * fx_rate


@dataclass(frozen=True, slots=True)
class Position:
    """Base fields for an account position."""
    instrument_id: str
    ticker: str = ""
    quantity_lots: int = 0
    average_price: Decimal = Decimal("0")
    current_price: Decimal = Decimal("0")
    unrealized_pnl: Decimal = Decimal("0")
    blocked_lots: int = 0
    fractional_qty: Decimal = Decimal("0")


@dataclass(frozen=True, slots=True)
class AccountState:
    """Account equity, total currency value (`cash`), and open positions."""
    account_id: str; equity: Decimal; cash: Decimal
    currency: str = "RUB"
    positions: dict[str, Position] = field(default_factory=dict)
    daily_pnl: Decimal = Decimal("0")
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass(frozen=True, slots=True)
class OrderRequest:
    """Instruction to submit an order to a broker."""
    instrument_id: str
    side: OrderSide
    quantity_lots: int
    order_type: OrderType = OrderType.MARKET
    limit_price: Decimal | None = None
    client_order_id: str = ""

    def __post_init__(self) -> None:
        if type(self.quantity_lots) is not int or self.quantity_lots <= 0:
            raise ValueError("Order quantity_lots must be a positive int")
        if self.order_type == OrderType.LIMIT and self.limit_price is None:
            raise ValueError("LIMIT order requires limit_price")
        if self.limit_price is not None and (not self.limit_price.is_finite() or self.limit_price <= Decimal("0")):
            raise ValueError("limit_price must be finite and positive")
        if self.client_order_id:
            if len(self.client_order_id) > 36:
                raise ValueError("client_order_id must be <= 36 chars")
            uuid.UUID(self.client_order_id)


@dataclass(frozen=True, slots=True)
class OrderResult:
    """Execution outcome returned by a broker."""
    order_id: str
    instrument_id: str
    side: OrderSide
    requested_lots: int
    executed_lots: int
    executed_price: Decimal | None
    status: OrderStatus
    message: str = ""
    is_stop: bool = False


@dataclass(frozen=True, slots=True)
class TargetWeight:
    """Desired portfolio weight for an instrument (e.g. -1.0 to 1.0)."""
    instrument_id: str
    weight: Decimal
    reason: str = ""
    timestamp: datetime | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


Signal = TargetWeight


def is_futures_class_code(class_code: str) -> bool:
    """Return True for futures boards such as SPBFUT and SPBDMFUT."""
    return class_code.strip().upper().endswith("FUT")


@dataclass(frozen=True, slots=True)
class StrategyContext:
    """Read-only market and account context passed to a strategy."""
    account: AccountState
    instrument: InstrumentInfo
    orderbook: OrderBookSnapshot | None = None
    history: list[Bar] = field(default_factory=list)

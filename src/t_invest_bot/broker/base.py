"""Abstract broker adapter interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal

from t_invest_bot.models import (
    AccountState,
    Bar,
    InstrumentInfo,
    OrderBookSnapshot,
    OrderRequest,
    OrderResult,
)


class BrokerError(RuntimeError):
    """Raised when a broker operation fails."""


class PreSubmitBrokerError(BrokerError):
    """Raised when pre-submission validation rejects an order before API submission."""


class OrderNotSentError(PreSubmitBrokerError):
    """Raised when a transient failure stopped an order before submission; the same order is safe to retry."""


class BrokerAdapter(ABC):
    """Unified interface for paper, sandbox, and live brokers."""

    @abstractmethod
    def get_instrument(self, ticker: str, class_code: str | None = None) -> InstrumentInfo:
        """Resolve an instrument by ticker (and optional class_code) or FIGI/UID."""

    @abstractmethod
    def get_candles(
        self,
        instrument_id: str,
        timeframe: str,
        lookback_bars: int,
    ) -> list[Bar]:
        """Fetch recent historical/live OHLCV bars ordered oldest to newest."""

    @abstractmethod
    def get_orderbook(self, instrument_id: str, depth: int = 10) -> OrderBookSnapshot:
        """Fetch current order book snapshot."""

    @abstractmethod
    def get_account_state(self) -> AccountState:
        """Fetch current account equity, cash, and open positions."""

    @abstractmethod
    def place_order(self, request: OrderRequest) -> OrderResult:
        """Submit a market or limit order and return execution details."""

    @abstractmethod
    def cancel_all_orders(self, instrument_id: str | None = None) -> int:
        """Cancel active orders (optionally filtered by instrument) and return count."""

    def get_open_orders(self, instrument_id: str | None = None) -> list[OrderResult]:
        """Return currently open/active orders (optionally filtered by instrument)."""
        return []

    def get_order_state(self, order_id: str, by_request_id: bool = False) -> OrderResult | None:
        """Return current execution state for `order_id`, if known."""
        return None

    def get_fx_rate(self, from_currency: str, to_currency: str) -> Decimal | None:
        """Return FX rate from `from_currency` to `to_currency`, or None if unavailable."""
        return Decimal("1") if from_currency.upper() == to_currency.upper() else None

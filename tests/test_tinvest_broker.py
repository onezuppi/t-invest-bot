"""Tests for TInvestBroker using a mocked t_tech.invest SDK."""

from __future__ import annotations

import sys
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from t_invest_bot.broker.tinvest import TInvestBroker
from t_invest_bot.models import OrderRequest, OrderSide, OrderStatus, OrderType


class _FakeInstrumentIdType(Enum):
    INSTRUMENT_ID_TYPE_FIGI = 1
    INSTRUMENT_ID_TYPE_TICKER = 2
    INSTRUMENT_ID_TYPE_UID = 3


class _FakeCandleInterval(Enum):
    CANDLE_INTERVAL_1_MIN = 1
    CANDLE_INTERVAL_5_MIN = 2
    CANDLE_INTERVAL_15_MIN = 3
    CANDLE_INTERVAL_HOUR = 4
    CANDLE_INTERVAL_DAY = 5


class _FakeOrderDirection(Enum):
    ORDER_DIRECTION_BUY = 1
    ORDER_DIRECTION_SELL = 2


class _FakeOrderType(Enum):
    ORDER_TYPE_LIMIT = 1
    ORDER_TYPE_MARKET = 2


class _FakeQuotation:
    def __init__(self, units: int, nano: int) -> None:
        self.units = units
        self.nano = nano


def _q(units: int, nano: int = 0) -> SimpleNamespace:
    return SimpleNamespace(units=units, nano=nano)


def _mv(units: int, nano: int = 0, currency: str = "rub") -> SimpleNamespace:
    return SimpleNamespace(units=units, nano=nano, currency=currency)


class TInvestBrokerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake_sdk = SimpleNamespace(
            InstrumentIdType=_FakeInstrumentIdType,
            CandleInterval=_FakeCandleInterval,
            OrderDirection=_FakeOrderDirection,
            OrderType=_FakeOrderType,
            Quotation=_FakeQuotation,
        )
        self.client = MagicMock()
        self.client.users.get_accounts.return_value = SimpleNamespace(
            accounts=[SimpleNamespace(id="sbx-acc-1")]
        )

        @contextmanager
        def factory():
            yield self.client

        self.broker = TInvestBroker(
            token="test-token",
            sandbox=True,
            client_factory=factory,
            sdk_module=self.fake_sdk,
        )

    def test_get_instrument_by_ticker_and_class_code(self) -> None:
        self.client.instruments.get_instrument_by.return_value = SimpleNamespace(
            instrument=SimpleNamespace(
                uid="uid-btcusd",
                figi="FUTBTC001",
                ticker="BTCUSDperp",
                class_code="SPBFUT",
                name="BTC Perpetual",
                currency="usd",
                lot=1,
                min_price_increment=_q(0, 10_000_000),
                instrument_type="futures",
            )
        )
        self.client.instruments.get_futures_margin.return_value = SimpleNamespace(
            min_price_increment=_q(0, 10_000_000),
            min_price_increment_amount=_q(1, 0),
        )
        info = self.broker.get_instrument("BTCUSDperp", "SPBFUT")
        self.assertEqual(info.uid, "uid-btcusd")
        self.assertEqual(info.class_code, "SPBFUT")
        self.assertEqual(info.currency, "USD")
        self.assertEqual(info.min_price_increment, Decimal("0.01"))

    def test_get_candles_and_orderbook(self) -> None:
        now = datetime.now(timezone.utc)
        self.client.market_data.get_candles.return_value = SimpleNamespace(
            candles=[
                SimpleNamespace(
                    time=now,
                    open=_q(100, 0),
                    high=_q(105, 500_000_000),
                    low=_q(99, 0),
                    close=_q(104, 250_000_000),
                    volume=42,
                    is_complete=True,
                )
            ]
        )
        bars = self.broker.get_candles("uid-1", "1h", 10)
        self.assertEqual(len(bars), 1)
        self.assertEqual(bars[0].close, Decimal("104.25"))

        self.client.market_data.get_order_book.return_value = SimpleNamespace(
            orderbook_ts=now,
            bids=[SimpleNamespace(price=_q(104, 0), quantity=5)],
            asks=[SimpleNamespace(price=_q(104, 500_000_000), quantity=7)],
            last_price=_q(104, 250_000_000),
        )
        book = self.broker.get_orderbook("uid-1", depth=5)
        self.assertEqual(book.best_bid, Decimal("104"))
        self.assertEqual(book.best_ask, Decimal("104.5"))

    def test_account_state_place_order_and_cancel(self) -> None:
        self.client.operations.get_portfolio.return_value = SimpleNamespace(
            total_amount_portfolio=_mv(500000, 0, "rub"),
            total_amount_currencies=_mv(200000, 0, "rub"),
            daily_yield=_q(1500, 0),
            positions=[
                SimpleNamespace(
                    instrument_uid="uid-1",
                    figi="BBG1",
                    ticker="SBER",
                    quantity_lots=_q(10, 0),
                    average_position_price=_mv(250, 0),
                    current_price=_mv(260, 0),
                    expected_yield=_q(100, 0),
                )
            ],
        )
        self.client.instruments.get_instrument_by.return_value = SimpleNamespace(
            instrument=SimpleNamespace(
                uid="uid-1", figi="BBG004730N88", ticker="SBER", class_code="TQBR",
                name="Sber", currency="rub", lot=10,
                min_price_increment=_q(0, 10_000_000), instrument_type="share",
            )
        )
        state = self.broker.get_account_state()
        self.assertEqual(state.account_id, "sbx-acc-1")
        self.assertEqual(state.equity, Decimal("500000"))
        self.assertEqual(state.positions["uid-1"].quantity_lots, 10)

        self.client.orders.get_max_lots.return_value = SimpleNamespace(buy_limits=SimpleNamespace(buy_max_lots=10, buy_max_market_lots=10))
        self.client.orders.post_order.return_value = SimpleNamespace(
            order_id="ord-123",
            execution_report_status="EXECUTION_REPORT_STATUS_FILL",
            executed_order_price=_mv(260, 0),
            lots_executed=2,
        )
        self.client.market_data.get_trading_status.return_value = SimpleNamespace(
            api_trade_available_flag=True, limit_order_available_flag=True, market_order_available_flag=True, trading_status="NORMAL"
        )
        res = self.broker.place_order(
            OrderRequest(
                instrument_id="uid-1",
                side=OrderSide.BUY,
                quantity_lots=2,
                order_type=OrderType.LIMIT,
                limit_price=Decimal("260.5"),
            )
        )
        self.assertEqual(res.status, OrderStatus.FILLED)
        self.assertEqual(res.executed_lots, 2)
        self.assertEqual(res.executed_price, Decimal("260"))

        self.client.orders.get_orders.return_value = SimpleNamespace(
            orders=[SimpleNamespace(order_id="ord-999", instrument_uid="uid-1")]
        )
        cancelled = self.broker.cancel_all_orders("uid-1")
        self.assertEqual(cancelled, 1)
        self.client.orders.cancel_order.assert_called_once_with(
            account_id="sbx-acc-1", order_id="ord-999"
        )


if __name__ == "__main__":
    unittest.main()

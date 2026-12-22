from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

from t_invest_bot.broker.base import BrokerError, PreSubmitBrokerError
from t_invest_bot.broker.tinvest.broker import TInvestBroker
from t_invest_bot.broker.tinvest.market_data import fetch_trading_schedule_open
from t_invest_bot.broker.tinvest.orders import assert_tradable
from t_invest_bot.execution import rebalance_to_weight
from t_invest_bot.models import AccountState, InstrumentInfo, OrderRequest, OrderSide, OrderType, Position
from t_invest_bot.risk import RiskManager


class Round26FixesTests(unittest.TestCase):
    def test_limits_loading_in_progress_and_futures_margin_refresh(self) -> None:
        client = MagicMock()
        sdk = SimpleNamespace(
            InstrumentIdType=SimpleNamespace(INSTRUMENT_ID_TYPE_UID="UID", INSTRUMENT_ID_TYPE_ID="ID", INSTRUMENT_ID_TYPE_TICKER="T"),
            CandleInterval=SimpleNamespace(), GetFuturesMarginRequest=lambda instrument_id: SimpleNamespace(instrument_id=instrument_id),
        )
        client.instruments.get_instrument_by.return_value = SimpleNamespace(
            instrument=SimpleNamespace(uid="u-fut", figi="f1", ticker="BTCUSDperp", class_code="SPBFUT", lot=1, currency="usd", instrument_type="futures", min_price_increment=SimpleNamespace(units=1, nano=0))
        )
        client.instruments.get_futures_margin.side_effect = [
            SimpleNamespace(min_price_increment_amount=SimpleNamespace(units=1, nano=0)),
            SimpleNamespace(min_price_increment_amount=SimpleNamespace(units=2, nano=0)),
        ]
        broker = TInvestBroker(token="t", account_id="a1", sandbox=True, client_factory=lambda: MagicMock(__enter__=lambda s: client, __exit__=lambda s, *a: False), sdk_module=sdk)
        self.assertEqual(broker.get_instrument("BTCUSDperp", "SPBFUT").min_price_increment_amount, Decimal("1"))
        self.assertEqual(broker.get_instrument("BTCUSDperp", "SPBFUT").min_price_increment_amount, Decimal("2"))
        client.operations.get_portfolio.return_value = SimpleNamespace(total_amount_portfolio=SimpleNamespace(units=100, nano=0, currency="rub"), total_amount_currencies=None, daily_yield=None, positions=[])
        client.operations.get_positions.return_value = SimpleNamespace(limits_loading_in_progress=True, securities=[], futures=[])
        with self.assertRaises(BrokerError):
            broker.get_account_state()

    def test_trading_status_matrix_schedule_ttl_and_zero_qty_blocked_guard(self) -> None:
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR")
        client = MagicMock()
        for st in ("CLOSING_PERIOD", "CLOSING_AUCTION", "TRADING_AT_CLOSING_AUCTION_PRICE"):
            client.market_data.get_trading_status.return_value = SimpleNamespace(api_trade_available_flag=True, limit_order_available_flag=True, market_order_available_flag=True, only_best_price=False, trading_status=st)
            assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.LIMIT, Decimal("10")), inst, sandbox=False)
            assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.MARKET), inst, sandbox=False)
        for st in ("DISCRETE_AUCTION", "DARK_POOL_AUCTION"):
            client.market_data.get_trading_status.return_value = SimpleNamespace(api_trade_available_flag=True, limit_order_available_flag=True, market_order_available_flag=True, only_best_price=False, trading_status=st)
            with self.assertRaises(PreSubmitBrokerError):
                assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.LIMIT, Decimal("10")), inst, sandbox=False)
        now = datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc)
        client.instruments.trading_schedules.return_value = SimpleNamespace(exchanges=[SimpleNamespace(days=[SimpleNamespace(date=now, is_trading_day=True, intervals=[], start_time=now - timedelta(hours=1), end_time=now + timedelta(hours=1))])])
        cache = {("MOEX", now.date()): (0.0, SimpleNamespace(date=now, is_trading_day=False))}
        self.assertTrue(fetch_trading_schedule_open(client, "MOEX", now, cache))
        acc_blk = AccountState("a", Decimal("100"), Decimal("100"), "RUB", {"u1": Position("u1", "SBER", 0, Decimal("10"), Decimal("10"), blocked_lots=1)})
        with self.assertRaises(RuntimeError):
            rebalance_to_weight(MagicMock(), inst, acc_blk, Decimal("10"), Decimal("0.5"), OrderType.MARKET)

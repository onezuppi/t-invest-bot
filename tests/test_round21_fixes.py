from __future__ import annotations

import unittest
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

from t_invest_bot.broker.base import PreSubmitBrokerError
from t_invest_bot.broker.tinvest.market_data import fetch_trading_schedule_open
from t_invest_bot.broker.tinvest.orders import assert_tradable
from t_invest_bot.execution import liquidate_all_positions, rebalance_to_weight
from t_invest_bot.models import AccountState, InstrumentInfo, OrderRequest, OrderResult, OrderSide, OrderStatus, OrderType, Position, TargetWeight
from t_invest_bot.risk import RiskConfig, RiskManager


class Round21FixesTests(unittest.TestCase):
    def test_liquidate_does_not_repeat_order_on_stale_portfolio(self) -> None:
        broker = MagicMock()
        stale = AccountState("a", Decimal("1000"), Decimal("1000"), "RUB", {"u1": Position("u1", "SBER", 2, Decimal("100"), Decimal("100"))})
        broker.get_account_state.return_value = stale
        broker.get_open_orders.return_value = []
        broker.place_order.return_value = OrderResult("o1", "u1", OrderSide.SELL, 2, 2, Decimal("100"), OrderStatus.FILLED)
        with self.assertRaises(RuntimeError):
            liquidate_all_positions(broker, stale, poll_interval=0.001)
        self.assertEqual(broker.place_order.call_count, 1)

    def test_live_schedule_open_does_not_bypass_local_schedule_and_partial_verify(self) -> None:
        rm = RiskManager(RiskConfig(schedule_profile="custom", schedule_start_msk=time(10, 0), schedule_end_msk=time(18, 0)))
        early = datetime(2026, 6, 1, 5, 0, tzinfo=timezone.utc)  # 08:00 MSK
        self.assertFalse(rm.evaluate(TargetWeight("u1", Decimal("0.5"), "t"), AccountState("a", Decimal("100"), Decimal("100"), "RUB", {}), Decimal("0"), now=early, schedule_open_override=None).approved)
        self.assertFalse(rm.evaluate(TargetWeight("u1", Decimal("0.5"), "t"), AccountState("a", Decimal("100"), Decimal("100"), "RUB", {}), Decimal("0"), now=early, schedule_open_override=False).approved)
        broker = MagicMock()
        broker.place_order.return_value = OrderResult("o1", "u1", OrderSide.BUY, 5, 2, Decimal("10"), OrderStatus.CANCELLED)
        broker.get_account_state.return_value = AccountState("a", Decimal("100"), Decimal("100"), "RUB", {})
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR")
        with self.assertRaises(RuntimeError):
            rebalance_to_weight(broker, inst, AccountState("a", Decimal("100"), Decimal("100"), "RUB", {}), Decimal("10"), Decimal("0.5"), OrderType.LIMIT, verify_fill=True)

    def test_trading_day_intervals_clearing_gap_and_trading_statuses(self) -> None:
        now = datetime(2026, 6, 1, 11, 5, tzinfo=timezone.utc)
        iv1 = SimpleNamespace(start_time=now - timedelta(hours=2), end_time=now - timedelta(minutes=10))
        iv2 = SimpleNamespace(start_time=now + timedelta(minutes=10), end_time=now + timedelta(hours=2))
        client = MagicMock()
        client.instruments.trading_schedules.return_value = SimpleNamespace(exchanges=[SimpleNamespace(days=[SimpleNamespace(date=now, is_trading_day=True, intervals=[iv1, iv2], start_time=iv1.start_time, end_time=iv2.end_time)])])
        self.assertFalse(fetch_trading_schedule_open(client, "MOEX", now, {}))
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR")
        for st_name in ("OPENING_AUCTION_PERIOD", "CLOSING_AUCTION", "SESSION_ASSIGNED"):
            client.market_data.get_trading_status.return_value = SimpleNamespace(api_trade_available_flag=True, limit_order_available_flag=True, market_order_available_flag=True, only_best_price=False, trading_status=st_name)
            assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.LIMIT, Decimal("10")), inst, sandbox=False)
        for st_name in ("BREAK_IN_TRADING", "DISCRETE_AUCTION"):
            client.market_data.get_trading_status.return_value = SimpleNamespace(api_trade_available_flag=True, limit_order_available_flag=True, market_order_available_flag=True, only_best_price=False, trading_status=st_name)
            with self.assertRaises(PreSubmitBrokerError):
                assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.LIMIT, Decimal("10")), inst, sandbox=False)

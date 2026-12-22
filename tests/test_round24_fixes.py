from __future__ import annotations

import unittest
from datetime import datetime, time, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

from t_invest_bot.engine import EngineConfig, TradingEngine
from t_invest_bot.execution import liquidate_all_positions, rebalance_to_weight
from t_invest_bot.models import AccountState, Bar, InstrumentInfo, OrderBookSnapshot, OrderResult, OrderSide, OrderStatus, OrderType, Position, TargetWeight
from t_invest_bot.risk import RiskConfig, RiskManager
from t_invest_bot.strategy.base import Strategy


class _Strat24(Strategy):
    name, timeframe = "s24", "1h"
    def on_bar(self, bar: Bar, context: object) -> TargetWeight:
        return TargetWeight(context.instrument.uid, Decimal("0.5"), "go")


class Round24FixesTests(unittest.TestCase):
    def test_rebalance_and_kill_switch_chunk_large_orders(self) -> None:
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR", lot=1)
        acc0 = AccountState("a", Decimal("100"), Decimal("100"), "RUB", {})
        acc3 = AccountState("a", Decimal("100"), Decimal("100"), "RUB", {"u1": Position("u1", "SBER", 3, Decimal("10"), Decimal("10"))})
        acc5 = AccountState("a", Decimal("100"), Decimal("100"), "RUB", {"u1": Position("u1", "SBER", 5, Decimal("10"), Decimal("10"))})
        broker = MagicMock()
        broker.get_max_order_lots.return_value = 3
        broker.place_order.side_effect = [
            OrderResult("o1", "u1", OrderSide.BUY, 3, 3, Decimal("10"), OrderStatus.FILLED),
            OrderResult("o2", "u1", OrderSide.BUY, 2, 2, Decimal("10"), OrderStatus.FILLED),
        ]
        broker.get_account_state.side_effect = [acc3, acc5]
        res = rebalance_to_weight(broker, inst, acc0, Decimal("10"), Decimal("0.5"), OrderType.MARKET, verify_fill=True)
        self.assertEqual(res.order_id, "o2")
        self.assertEqual([c.args[0].quantity_lots for c in broker.place_order.call_args_list], [3, 2])
        b2 = MagicMock()
        b2.get_instrument.return_value = inst
        b2.get_max_order_lots.return_value = 2
        b2.get_open_orders.return_value = []
        b2.place_order.side_effect = [
            OrderResult("k1", "u1", OrderSide.SELL, 2, 2, Decimal("10"), OrderStatus.FILLED),
            OrderResult("k2", "u1", OrderSide.SELL, 2, 2, Decimal("10"), OrderStatus.FILLED),
            OrderResult("k3", "u1", OrderSide.SELL, 1, 1, Decimal("10"), OrderStatus.FILLED),
        ]
        b2.get_account_state.side_effect = [acc3, AccountState("a", Decimal("100"), Decimal("100"), "RUB", {"u1": Position("u1", "SBER", 1, Decimal("10"), Decimal("10"))}), acc0]
        kres = liquidate_all_positions(b2, acc5, poll_interval=0.001)
        self.assertEqual(kres.order_id, "k3")
        self.assertEqual([c.args[0].quantity_lots for c in b2.place_order.call_args_list], [2, 2, 1])

    def test_exchange_api_schedule_authoritative_for_spb_not_custom(self) -> None:
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR", exchange="MOEX")
        bar = Bar(datetime(2028, 1, 10, 10, 0, tzinfo=timezone.utc), Decimal("100"), Decimal("101"), Decimal("99"), Decimal("100"), 10, True)
        broker = MagicMock()
        broker.get_account_state.return_value = AccountState("a", Decimal("1000"), Decimal("1000"), "RUB", {})
        broker.get_instrument.return_value = inst
        broker.get_candles.return_value = [bar]
        broker.get_orderbook.return_value = OrderBookSnapshot("u1", bar.timestamp, [], [])
        broker.get_open_orders.return_value = []
        broker.is_trading_open.return_value = True
        broker.place_order.return_value = OrderResult("o1", "u1", OrderSide.BUY, 5, 5, Decimal("100"), OrderStatus.FILLED)
        eng_api = TradingEngine(_Strat24(), broker, RiskManager(RiskConfig(schedule_profile="spb_crypto")), EngineConfig("SBER"))
        self.assertIsNotNone(eng_api.step())
        eng_custom = TradingEngine(_Strat24(), broker, RiskManager(RiskConfig(schedule_profile="custom", schedule_start_msk=time(22, 0), schedule_end_msk=time(23, 0))), EngineConfig("SBER"))
        self.assertIsNone(eng_custom.step())

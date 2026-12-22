from __future__ import annotations

import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

from t_invest_bot.broker.base import PreSubmitBrokerError
from t_invest_bot.broker.tinvest.convert import map_instrument
from t_invest_bot.broker.tinvest.orders import assert_tradable
from t_invest_bot.execution import liquidate_all_positions, rebalance_to_weight
from t_invest_bot.models import AccountState, InstrumentInfo, OrderRequest, OrderSide, OrderType, Position


class Round27FixesTests(unittest.TestCase):
    def test_market_flag_governs_auction_liquidation(self) -> None:
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR")
        client = MagicMock()
        client.market_data.get_trading_status.return_value = SimpleNamespace(api_trade_available_flag=True, limit_order_available_flag=True, market_order_available_flag=True, only_best_price=False, trading_status="TRADING_AT_CLOSING_AUCTION_PRICE")
        assert_tradable(client, OrderRequest("u1", OrderSide.SELL, 1, OrderType.MARKET), inst, sandbox=False)
        client.market_data.get_trading_status.return_value = SimpleNamespace(api_trade_available_flag=True, limit_order_available_flag=True, market_order_available_flag=False, only_best_price=False, trading_status="CLOSING_AUCTION")
        with self.assertRaises(PreSubmitBrokerError):
            assert_tradable(client, OrderRequest("u1", OrderSide.SELL, 1, OrderType.MARKET), inst, sandbox=False)

    def test_short_disabled_and_zero_max_order_lots_fail_closed(self) -> None:
        inst = map_instrument(SimpleNamespace(uid="u1", figi="f1", ticker="SBER", class_code="TQBR", short_enabled_flag=False))
        self.assertFalse(inst.short_enabled_flag)
        acc = AccountState("a", Decimal("100"), Decimal("100"), "RUB", {"u1": Position("u1", "SBER", 2, Decimal("10"), Decimal("10"))})
        with self.assertRaises(PreSubmitBrokerError):
            rebalance_to_weight(MagicMock(), inst, acc, Decimal("10"), Decimal("-0.5"), OrderType.MARKET)
        b_zero = MagicMock()
        b_zero.get_max_order_lots.return_value = 0
        b_zero.get_instrument.return_value = inst
        b_zero.get_open_orders.return_value = []
        with self.assertRaises(PreSubmitBrokerError):
            rebalance_to_weight(b_zero, inst, AccountState("a", Decimal("100"), Decimal("100"), "RUB", {}), Decimal("10"), Decimal("0.5"), OrderType.MARKET)
        with self.assertRaises(PreSubmitBrokerError):
            liquidate_all_positions(b_zero, acc)

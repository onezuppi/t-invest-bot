from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, time, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

from t_invest_bot.broker.base import PreSubmitBrokerError
from t_invest_bot.broker.tinvest.convert import map_instrument
from t_invest_bot.broker.tinvest.limits import assert_max_lots
from t_invest_bot.engine import EngineConfig, TradingEngine
from t_invest_bot.engine_state import EngineStateStore
from t_invest_bot.execution import liquidate_all_positions
from t_invest_bot.models import AccountState, Bar, InstrumentInfo, OrderRequest, OrderSide, OrderType, Position
from t_invest_bot.risk import RiskConfig, RiskManager
from t_invest_bot.schedule import is_exchange_open
from t_invest_bot.strategy.registry import load_strategy


class Round19FixesTests(unittest.TestCase):
    def test_instrument_exchange_mapped_and_kill_switch_persisted_before_liquidate(self) -> None:
        inst = map_instrument(SimpleNamespace(uid="u1", figi="f1", ticker="SBER", class_code="TQBR", exchange="MOEX"))
        self.assertEqual(inst.exchange, "MOEX")
        with tempfile.TemporaryDirectory() as tmp:
            broker = MagicMock()
            broker.get_account_state.return_value = AccountState("acc", Decimal("900"), Decimal("900"), "RUB", {}, daily_pnl=Decimal("-100"))
            broker.get_open_orders.side_effect = RuntimeError("network_down")
            eng = TradingEngine(load_strategy("stub"), broker, RiskManager(RiskConfig(max_daily_loss_pct=Decimal("0.05"))), EngineConfig("SBER", state_dir=tmp))
            with self.assertRaises(RuntimeError):
                eng.step()
            rm2 = RiskManager(RiskConfig(max_daily_loss_pct=Decimal("0.05")))
            EngineStateStore(tmp, "stub", "SBER").load(load_strategy("stub"), rm2, expected_account_id="acc")
            self.assertTrue(rm2.kill_switch_active)

    def test_liquidate_rejects_fractional_or_blocked_only_and_max_lots_fails_closed(self) -> None:
        broker = MagicMock()
        acc_frac = AccountState("a", Decimal("100"), Decimal("100"), "RUB", {"u1": Position("u1", "SBER", 0, Decimal("1"), Decimal("1"), fractional_qty=Decimal("0.5"))})
        with self.assertRaises(RuntimeError):
            liquidate_all_positions(broker, acc_frac)
        acc_blk = AccountState("a", Decimal("100"), Decimal("100"), "RUB", {"u1": Position("u1", "SBER", 0, Decimal("1"), Decimal("1"), blocked_lots=1)})
        with self.assertRaises(RuntimeError):
            liquidate_all_positions(broker, acc_blk)
        client = MagicMock()
        client.orders.get_max_lots.return_value = SimpleNamespace(buy_limits=None)
        with self.assertRaises(PreSubmitBrokerError):
            assert_max_lots(client, SimpleNamespace(), "acc", OrderRequest("u1", OrderSide.BUY, 1, OrderType.MARKET))

    def test_moex_forts_2026_holidays_closed(self) -> None:
        for d in (date(2026, 1, 1), date(2026, 1, 7), date(2026, 12, 31)):
            self.assertFalse(is_exchange_open(datetime.combine(d, time(12, 0)), "moex_forts", None, time(23, 55), (0, 1, 2, 3, 4), frozenset()))

"""Regression tests for Round 15 findings."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from t_invest_bot.broker.paper import PaperBroker, PaperBrokerConfig
from t_invest_bot.engine import EngineConfig, TradingEngine
from t_invest_bot.execution import liquidate_all_positions
from t_invest_bot.models import AccountState, Bar, OrderRequest, OrderResult, OrderSide, OrderStatus, OrderType, Position
from t_invest_bot.risk import RiskConfig, RiskManager


class Round15FixesTests(unittest.TestCase):
    def test_kill_switch_cancels_stop_order_without_calling_get_order_state(self) -> None:
        broker = MagicMock()
        stop_ord = OrderResult("so-1", "u1", OrderSide.BUY, 1, 0, None, OrderStatus.NEW, is_stop=True)
        broker.get_instrument.return_value = SimpleNamespace(uid="u1")
        broker.get_open_orders.side_effect = [[stop_ord], [], [], [], []]
        broker.get_account_state.side_effect = [
            AccountState("a1", Decimal("1000"), Decimal("1000"), positions={"u1": Position("u1", "SBER", 1)}),
            AccountState("a1", Decimal("900"), Decimal("900"), positions={}),
        ]
        broker.place_order.return_value = OrderResult("c1", "u1", OrderSide.SELL, 1, 1, Decimal("100"), OrderStatus.FILLED)
        eng = TradingEngine(SimpleNamespace(name="s", timeframe="1h", config_fingerprint=lambda: "fp"), broker, RiskManager(RiskConfig(enforce_schedule=False)), EngineConfig("SBER", "TQBR"))
        res = eng._liquidate(AccountState("a1", Decimal("900"), Decimal("900"), daily_pnl=Decimal("-100")))
        self.assertEqual(res.status, OrderStatus.FILLED)
        broker.get_order_state.assert_not_called()

    def test_liquidate_all_positions_fails_closed_on_unknown(self) -> None:
        broker = MagicMock()
        broker.get_open_orders.return_value = []
        broker.place_order.return_value = OrderResult("o1", "u1", OrderSide.SELL, 1, 0, None, OrderStatus.UNKNOWN)
        acct = AccountState("a1", Decimal("1000"), Decimal("1000"), positions={"u1": Position("u1", "SBER", 1)})
        with self.assertRaises(RuntimeError):
            liquidate_all_positions(broker, acct)
        self.assertEqual(broker.place_order.call_count, 1)

    def test_paper_seed_bars_charges_carry_on_next_day_and_updates_daily_pnl(self) -> None:
        pb = PaperBroker(PaperBrokerConfig(initial_cash=Decimal("10000"), spread_bps=Decimal("0"), slippage_bps=Decimal("0"), overnight_carry_bps=Decimal("100")))
        inst = pb.get_instrument("SBER", "TQBR")
        t0 = datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc)
        pb.seed_bars(inst.uid, [Bar(t0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 1)])
        pb.place_order(OrderRequest(inst.uid, OrderSide.BUY, 10, OrderType.MARKET))
        pb.push_bar(inst.uid, Bar(t0 + timedelta(days=1), Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 1))
        st = pb.get_account_state()
        self.assertEqual(st.cash, Decimal("8990.00"))
        self.assertEqual(st.daily_pnl, Decimal("-10.00"))

    def test_moex_dsvd_opens_at_0950_msk(self) -> None:
        rm = RiskManager(RiskConfig(enforce_schedule=True, schedule_profile="moex_forts"))
        self.assertTrue(rm.is_within_schedule(datetime(2027, 2, 23, 6, 50, tzinfo=timezone.utc)))   # 09:50 MSK
        self.assertFalse(rm.is_within_schedule(datetime(2027, 2, 23, 6, 49, tzinfo=timezone.utc)))  # 09:49 MSK


if __name__ == "__main__":
    unittest.main()

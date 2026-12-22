"""Regression tests for Round 13 findings."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import t_tech.invest as real_sdk
from t_invest_bot.broker.base import BrokerError, PreSubmitBrokerError
from t_invest_bot.broker.paper import PaperBroker, PaperBrokerConfig
from t_invest_bot.broker.tinvest.limits import assert_max_lots
from t_invest_bot.engine import EngineConfig, TradingEngine
from t_invest_bot.engine_state import EngineStateStore
from t_invest_bot.models import Bar, InstrumentInfo, OrderRequest, OrderSide, OrderType, TargetWeight
from t_invest_bot.risk import RiskConfig, RiskManager
from t_invest_bot.strategy.base import Strategy


class Round13FixesTests(unittest.TestCase):
    def test_pre_submit_error_clears_pending_client_order_id(self) -> None:
        broker = PaperBroker()
        inst = broker.get_instrument("SBER", "TQBR")
        t0 = datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc)
        broker.seed_bars(inst.uid, [Bar(t0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 1)])
        broker.place_order = MagicMock(side_effect=PreSubmitBrokerError("closed"))  # type: ignore[method-assign]
        class _S(Strategy):
            name, timeframe = "pre", "1h"
            def on_bar(self, b, ctx): return TargetWeight(ctx.instrument.uid, Decimal("0.5"))
        with tempfile.TemporaryDirectory() as tmp:
            eng = TradingEngine(_S(), broker, RiskManager(RiskConfig(enforce_schedule=False)), EngineConfig("SBER", "TQBR", state_dir=tmp, fail_closed_state=True))
            eng._state_store.save(_S(), eng.risk_manager, None, "paper-account")
            with self.assertRaises(PreSubmitBrokerError):
                eng.step()
            self.assertEqual(eng._state_store.pending_client_order_id, "")
            self.assertFalse(eng._state_store.reject_circuit_breaker)

    def test_assert_max_lots_respects_confirm_margin_trade_for_buy_and_sell(self) -> None:
        client = MagicMock()
        client.orders.get_max_lots.return_value = SimpleNamespace(
            buy_limits=SimpleNamespace(buy_max_lots=2), buy_margin_limits=SimpleNamespace(buy_max_lots=10),
            sell_limits=SimpleNamespace(sell_max_lots=1), sell_margin_limits=SimpleNamespace(sell_max_lots=5),
        )
        with self.assertRaises(PreSubmitBrokerError):
            assert_max_lots(client, real_sdk, "a", OrderRequest("u1", OrderSide.BUY, 3, OrderType.LIMIT, Decimal("10")), confirm_margin_trade=False)
        assert_max_lots(client, real_sdk, "a", OrderRequest("u1", OrderSide.BUY, 3, OrderType.LIMIT, Decimal("10")), confirm_margin_trade=True)
        with self.assertRaises(PreSubmitBrokerError):
            assert_max_lots(client, real_sdk, "a", OrderRequest("u1", OrderSide.SELL, 2, OrderType.LIMIT, Decimal("10")), confirm_margin_trade=False)
        assert_max_lots(client, real_sdk, "a", OrderRequest("u1", OrderSide.SELL, 2, OrderType.LIMIT, Decimal("10")), confirm_margin_trade=True)

    def test_paper_single_carry_per_instrument_and_figi_with_class_code(self) -> None:
        pb = PaperBroker(PaperBrokerConfig(initial_cash=Decimal("10000"), spread_bps=Decimal("0"), slippage_bps=Decimal("0"), overnight_carry_bps=Decimal("100")))
        s1 = InstrumentInfo("u1", "FIGI1", "SBER", "TQBR")
        s2 = InstrumentInfo("u2", "FIGI2", "GAZP", "TQBR")
        pb.register_instrument(s1)
        pb.register_instrument(s2)
        self.assertEqual(pb.get_instrument("FIGI1", "TQBR").uid, "u1")
        with self.assertRaises(BrokerError):
            pb.get_instrument("FIGI1", "SPBX")
        t0 = datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc)
        pb.seed_bars("u1", [Bar(t0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 1)])
        pb.seed_bars("u2", [Bar(t0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 1)])
        pb.place_order(OrderRequest("u1", OrderSide.BUY, 10, OrderType.MARKET))
        pb.push_bar("u2", Bar(t0 + timedelta(days=1), Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 1))
        self.assertEqual(pb.get_account_state().cash, Decimal("9000"))

    def test_moex_forts_2027_open_weekend_and_non_dict_state_rejected(self) -> None:
        rm = RiskManager(RiskConfig(enforce_schedule=True, schedule_profile="moex_forts"))
        self.assertTrue(rm.is_within_schedule(datetime(2027, 1, 9, 7, 0, tzinfo=timezone.utc)))  # Sat 10:00 MSK (open)
        self.assertFalse(rm.is_within_schedule(datetime(2027, 1, 2, 7, 0, tzinfo=timezone.utc)))  # Sat 10:00 MSK (closed)
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "s_SBER_TQBR.json").write_text("[]", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                EngineStateStore(tmp, "s", "SBER", fail_closed=True, class_code="TQBR").load(SimpleNamespace(), RiskManager(), "a", "fp")


if __name__ == "__main__":
    unittest.main()

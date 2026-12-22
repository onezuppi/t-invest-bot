"""Regression tests for Round 12 findings."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import t_tech.invest as real_sdk
from t_invest_bot.broker.base import BrokerError
from t_invest_bot.broker.paper import PaperBroker
from t_invest_bot.broker.tinvest import TInvestBroker
from t_invest_bot.broker.tinvest.orders import assert_tradable
from t_invest_bot.cli import main as cli_main
from t_invest_bot.emulator.data import validate_bars
from t_invest_bot.engine import EngineConfig, TradingEngine
from t_invest_bot.engine_state import EngineStateStore
from t_invest_bot.execution import liquidate_all_positions, rebalance_to_weight
from t_invest_bot.models import AccountState, Bar, InstrumentInfo, OrderRequest, OrderResult, OrderSide, OrderStatus, OrderType, Position, StrategyContext, TargetWeight
from t_invest_bot.risk import RiskConfig, RiskManager
from t_invest_bot.strategy.base import Strategy


class Round12FixesTests(unittest.TestCase):
    def test_blocked_shares_lot10_and_short_blocked_liquidation(self) -> None:
        client = MagicMock()
        client.users.get_accounts.return_value = SimpleNamespace(accounts=[SimpleNamespace(id="a1")])
        client.instruments.get_instrument_by.return_value = SimpleNamespace(
            instrument=SimpleNamespace(uid="u1", figi="f1", ticker="SBER", class_code="TQBR", lot=10, instrument_type="share")
        )
        client.operations.get_portfolio.return_value = SimpleNamespace(
            total_amount_portfolio=SimpleNamespace(units=10000, nano=0, currency="rub"),
            total_amount_currencies=SimpleNamespace(units=0, nano=0), daily_yield=SimpleNamespace(units=0, nano=0),
            positions=[SimpleNamespace(instrument_uid="u1", figi="f1", ticker="SBER", quantity=SimpleNamespace(units=-50, nano=0), blocked_lots=None)],
        )
        client.operations.get_positions.return_value = SimpleNamespace(
            securities=[SimpleNamespace(instrument_uid="u1", blocked=20)], futures=[]
        )
        @contextmanager
        def factory():
            yield client
        b = TInvestBroker(token="t", sandbox=True, client_factory=factory, sdk_module=real_sdk)
        inst = b.get_instrument("SBER", "TQBR")
        acct = b.get_account_state()
        self.assertEqual(acct.positions["u1"].blocked_lots, 2)
        mb = MagicMock()
        mb.get_fx_rate.return_value = Decimal("1")
        mb.place_order.return_value = SimpleNamespace(order_id="o1", side=OrderSide.BUY, requested_lots=3, status=OrderStatus.FILLED, executed_price=Decimal("10"))
        rebalance_to_weight(mb, inst, acct, Decimal("10"), Decimal("0"), OrderType.MARKET)
        self.assertEqual(mb.place_order.call_args.args[0].quantity_lots, 3)
        with self.assertRaises(RuntimeError):
            liquidate_all_positions(mb, acct)

    def test_reset_kill_switch_clears_last_target_weight(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rm = RiskManager()
            rm._kill_switch_active = True
            st = EngineStateStore(tmp, "stub", "SBER", class_code="TQBR")
            st.config_fingerprint = TradingEngine(SimpleNamespace(name="stub", config=""), PaperBroker(), rm, EngineConfig("SBER", "TQBR", state_dir=tmp))._config_fp
            st.save(SimpleNamespace(get_state=lambda: {}), rm, TargetWeight("paper-SBER:TQBR", Decimal("0.5")))
            self.assertEqual(cli_main(["--mode", "paper", "--ticker", "SBER", "--class-code", "TQBR", "--state-dir", tmp, "--reset-kill-switch"]), 0)
            self.assertIsNone(st.load(SimpleNamespace(), RiskManager()))

    def test_sandbox_strict_trading_status_corrupt_cal_and_paper_ambiguity(self) -> None:
        client = MagicMock()
        client.market_data.get_trading_status.return_value = SimpleNamespace(trading_status="UNKNOWN")
        with self.assertRaises(BrokerError):
            assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.MARKET), InstrumentInfo("u1", "f1", "SBER", "TQBR"), sandbox=True)
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "cal.json"
            bad.write_text("{bad", encoding="utf-8")
            with patch.dict(os.environ, {"TINVEST_SCHEDULE_CALENDAR_PATH": str(bad)}, clear=False):
                self.assertFalse(RiskManager(RiskConfig(enforce_schedule=True)).is_within_schedule(datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)))
        pb = PaperBroker()
        pb.register_instrument(InstrumentInfo("u1", "f1", "SBER", "TQBR"))
        pb.register_instrument(InstrumentInfo("u2", "f2", "SBER", "SPBX"))
        with self.assertRaises(BrokerError):
            pb.get_instrument("SBER")

    def test_sandbox_clamped_pending_fp_reject_and_emulator_30m_rejected(self) -> None:
        broker = PaperBroker()
        inst = broker.get_instrument("SBER", "TQBR")
        t0 = datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc)
        broker.seed_bars(inst.uid, [Bar(t0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 1)])
        class _Big(Strategy):
            name, timeframe = "big", "1h"
            def on_bar(self, bar, ctx): return TargetWeight(ctx.instrument.uid, Decimal("5.0"))
        rej = OrderResult("o1", inst.uid, OrderSide.BUY, 1, 0, None, OrderStatus.REJECTED, "denied")
        calls = {"place": 0}
        def flaky(req: OrderRequest) -> OrderResult:
            calls["place"] += 1
            if calls["place"] == 1:
                broker._terminal_orders[req.client_order_id] = rej
                raise RuntimeError("lost")
            return rej
        broker.place_order = flaky  # type: ignore[method-assign]
        with tempfile.TemporaryDirectory() as tmp:
            eng = TradingEngine(_Big(), broker, RiskManager(RiskConfig(max_leverage=Decimal("1.0"), enforce_schedule=False)), EngineConfig("SBER", "TQBR", state_dir=tmp, fail_closed_state=False))
            with self.assertRaises(RuntimeError):
                eng.step()
            eng.step()
            eng.step()
        self.assertEqual(calls["place"], 1)
        with self.assertRaises(ValueError):
            validate_bars([Bar(t0, Decimal("10"), Decimal("11"), Decimal("9"), Decimal("10"), 1), Bar(t0 + timedelta(minutes=30), Decimal("10"), Decimal("11"), Decimal("9"), Decimal("10"), 1)], timeframe="1h")


if __name__ == "__main__":
    unittest.main()

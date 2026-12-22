"""Regression tests for Round 11 findings."""

from __future__ import annotations

import sys
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import t_tech.invest as real_sdk
from t_invest_bot.broker.paper import PaperBroker, PaperBrokerConfig
from t_invest_bot.broker.tinvest import TInvestBroker
from t_invest_bot.broker.tinvest.orders import submit_order
from t_invest_bot.cli import main as cli_main
from t_invest_bot.engine import EngineConfig, TradingEngine
from t_invest_bot.engine_state import EngineStateStore
from t_invest_bot.execution import liquidate_all_positions, rebalance_to_weight
from t_invest_bot.models import AccountState, Bar, InstrumentInfo, OrderRequest, OrderSide, OrderStatus, OrderType, Position
from t_invest_bot.risk import RiskConfig, RiskManager
from t_invest_bot.strategy.base import Strategy


class Round11FixesTests(unittest.TestCase):
    def test_init_state_and_reset_kill_switch_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(cli_main(["--mode", "paper", "--ticker", "SBER", "--class-code", "TQBR", "--state-dir", tmp, "--init-state"]), 0)
            self.assertTrue(Path(tmp, "stub_SBER_TQBR.json").exists())
            self.assertTrue(Path(tmp, "heartbeat").exists())
            rm = RiskManager()
            rm._kill_switch_active = True
            st = EngineStateStore(tmp, "stub", "SBER", class_code="TQBR")
            st.config_fingerprint = TradingEngine(SimpleNamespace(name="stub", config=""), PaperBroker(), rm, EngineConfig("SBER", "TQBR", state_dir=tmp))._config_fp
            st.save(SimpleNamespace(get_state=lambda: {}), rm, None)
            self.assertEqual(cli_main(["--mode", "paper", "--ticker", "SBER", "--class-code", "TQBR", "--state-dir", tmp, "--reset-kill-switch"]), 0)
            rm2 = RiskManager()
            st.load(SimpleNamespace(), rm2)
            self.assertFalse(rm2.kill_switch_active)

    def test_stop_orders_listed_and_cancelled(self) -> None:
        client = MagicMock()
        client.users.get_accounts.return_value = SimpleNamespace(accounts=[SimpleNamespace(id="a1")])
        client.orders.get_orders.return_value = SimpleNamespace(orders=[])
        client.stop_orders.get_stop_orders.return_value = SimpleNamespace(stop_orders=[SimpleNamespace(stop_order_id="so-1", instrument_uid="u1", direction="BUY", lots_requested=2)])
        @contextmanager
        def factory():
            yield client
        b = TInvestBroker(token="t", sandbox=True, client_factory=factory, sdk_module=real_sdk)
        self.assertEqual(len(b.get_open_orders("u1")), 1)
        self.assertEqual(b.cancel_all_orders("u1"), 1)
        client.stop_orders.cancel_stop_order.assert_called_once_with(account_id="a1", stop_order_id="so-1")

    def test_step_saves_last_bar_ts_without_signal_and_blocked_lots_respected(self) -> None:
        broker = PaperBroker()
        inst = broker.get_instrument("SBER", "TQBR")
        broker.seed_bars(inst.uid, [Bar(datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc), Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 1)])
        class _Noop(Strategy):
            name, timeframe = "noop", "1h"
            def on_bar(self, bar, context): return None
        with tempfile.TemporaryDirectory() as tmp:
            eng = TradingEngine(_Noop(), broker, RiskManager(RiskConfig(enforce_schedule=False)), EngineConfig("SBER", "TQBR", state_dir=tmp))
            eng.step()
            self.assertTrue(Path(tmp, "noop_SBER_TQBR.json").exists())
        m_broker = MagicMock()
        m_broker.get_fx_rate.return_value = Decimal("1")
        m_broker.place_order.return_value = SimpleNamespace(order_id="o1", side=OrderSide.SELL, requested_lots=3, status=OrderStatus.FILLED, executed_price=Decimal("100"))
        acct = AccountState("a1", Decimal("1000"), Decimal("0"), positions={inst.uid: Position(inst.uid, "SBER", 5, blocked_lots=2)})
        rebalance_to_weight(m_broker, inst, acct, Decimal("100"), Decimal("0"), OrderType.MARKET)
        self.assertEqual(m_broker.place_order.call_args.args[0].quantity_lots, 3)
        with self.assertRaises(RuntimeError):
            liquidate_all_positions(m_broker, acct)

    def test_get_max_lots_receives_limit_price_and_paper_per_inst_carry(self) -> None:
        client = MagicMock()
        client.market_data.get_trading_status.return_value = SimpleNamespace(api_trade_available_flag=True, limit_order_available_flag=True, trading_status="NORMAL")
        client.orders.get_max_lots.return_value = SimpleNamespace(buy_limits=SimpleNamespace(buy_max_lots=10), buy_margin_limits=None)
        client.orders.post_order.return_value = SimpleNamespace(order_id="o1", execution_report_status="NEW", lots_executed=0, executed_order_price=None, message="")
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR", min_price_increment=Decimal("0.1"))
        submit_order(client, real_sdk, "a1", OrderRequest("u1", OrderSide.BUY, 1, OrderType.LIMIT, Decimal("100.19")), inst, False, False)
        self.assertEqual(client.orders.get_max_lots.call_args.args[0].price.nano, 100_000_000)
        pb = PaperBroker(PaperBrokerConfig(spot_equivalent_futures=True))
        inst_spb = pb.get_instrument("BTCUSDperp", "SPBFUT")
        self.assertEqual(pb.place_order(OrderRequest(inst_spb.uid, OrderSide.BUY, 1, OrderType.MARKET)).status, OrderStatus.FILLED)


if __name__ == "__main__":
    unittest.main()

"""Regression tests for Round 16 findings."""

from __future__ import annotations

import sys
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import t_tech.invest as real_sdk
from t_invest_bot.broker.base import BrokerError
from t_invest_bot.broker.tinvest import TInvestBroker
from t_invest_bot.cli import main as cli_main
from t_invest_bot.cli_args import build_parser
from t_invest_bot.engine_state import EngineStateStore
from t_invest_bot.execution import rebalance_to_weight
from t_invest_bot.models import AccountState, InstrumentInfo, OrderResult, OrderSide, OrderStatus, OrderType, Position
from t_invest_bot.risk import RiskConfig, RiskManager


class Round16FixesTests(unittest.TestCase):
    def test_verify_fill_detects_stale_portfolio(self) -> None:
        broker = MagicMock()
        broker.get_fx_rate.return_value = Decimal("1")
        broker.place_order.return_value = OrderResult("o1", "u1", OrderSide.BUY, 5, 5, Decimal("10"), OrderStatus.FILLED)
        acct = AccountState("a1", Decimal("1000"), Decimal("1000"), positions={})
        broker.get_account_state.return_value = acct  # stays stale at 0 lots
        with self.assertRaises(RuntimeError):
            rebalance_to_weight(broker, InstrumentInfo("u1", "f1", "SBER", "TQBR"), acct, Decimal("10"), Decimal("0.05"), OrderType.MARKET, verify_fill=True)

    def test_init_state_refuses_overwrite_and_reset_mutually_exclusive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(cli_main(["--mode", "paper", "--ticker", "SBER", "--class-code", "TQBR", "--state-dir", tmp, "--init-state"]), 0)
            with self.assertRaises(SystemExit):
                cli_main(["--mode", "paper", "--ticker", "SBER", "--class-code", "TQBR", "--state-dir", tmp, "--init-state"])
        with self.assertRaises(SystemExit):
            build_parser().parse_args(["--init-state", "--reset-kill-switch"])

    def test_schedule_start_enforced_on_spb_crypto_and_single_instance_lock(self) -> None:
        rm = RiskManager(RiskConfig(enforce_schedule=True, schedule_profile="spb_crypto", schedule_start_msk=datetime(2026, 12, 16, 9, 0).time()))
        self.assertFalse(rm.is_within_schedule(datetime(2026, 12, 16, 5, 0, tzinfo=timezone.utc)))  # 08:00 MSK < 09:00
        self.assertTrue(rm.is_within_schedule(datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)))   # 09:00 MSK
        with tempfile.TemporaryDirectory() as tmp:
            s1 = EngineStateStore(tmp, "s", "SBER", class_code="TQBR")
            s2 = EngineStateStore(tmp, "s", "SBER", class_code="TQBR")
            s1.acquire_lock()
            with self.assertRaises(RuntimeError):
                s2.acquire_lock()
            s1.release_lock()

    def test_sandbox_multi_account_rejected_and_fractional_position_safe(self) -> None:
        client = MagicMock()
        client.users.get_accounts.return_value = SimpleNamespace(accounts=[SimpleNamespace(id="a1"), SimpleNamespace(id="a2")])
        @contextmanager
        def factory():
            yield client
        b = TInvestBroker(token="t", sandbox=True, client_factory=factory, sdk_module=real_sdk)
        with self.assertRaises(BrokerError):
            b.get_account_state()
        client.users.get_accounts.return_value = SimpleNamespace(accounts=[SimpleNamespace(id="a1")])
        client.instruments.get_instrument_by.return_value = SimpleNamespace(instrument=SimpleNamespace(uid="u1", figi="f1", ticker="SBER", class_code="TQBR", lot=10, instrument_type="share"))
        inst = b.get_instrument("SBER", "TQBR")
        client.operations.get_portfolio.return_value = SimpleNamespace(
            total_amount_portfolio=SimpleNamespace(units=1000, nano=0, currency="rub"),
            total_amount_currencies=SimpleNamespace(units=0, nano=0), daily_yield=SimpleNamespace(units=0, nano=0),
            positions=[SimpleNamespace(instrument_uid="u1", figi="f1", ticker="SBER", quantity=SimpleNamespace(units=5, nano=0), blocked_lots=None)],
        )
        client.operations.get_positions.return_value = SimpleNamespace(securities=[], futures=[])
        acct = b.get_account_state()
        self.assertEqual(acct.positions["u1"].fractional_qty, Decimal("0.5"))
        with self.assertRaises(RuntimeError):
            rebalance_to_weight(b, inst, acct, Decimal("10"), Decimal("0"), OrderType.MARKET)


if __name__ == "__main__":
    unittest.main()

"""Kill-switch scope, rouble cash, unfunded accounts, and futures margin confirmation."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from contextlib import nullcontext
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

from t_invest_bot.broker.paper import PaperBroker
from t_invest_bot.broker.tinvest.broker import TInvestBroker
from t_invest_bot.cli_args import build_parser, validate_args
from t_invest_bot.engine import EngineConfig, TradingEngine
from t_invest_bot.models import AccountState, InstrumentInfo, OrderRequest, OrderSide, OrderType, Position, TargetWeight
from t_invest_bot.risk import RiskConfig, RiskManager
from t_invest_bot.strategy.base import AbstractStubStrategy


def _money(units: int, nano: int = 0, **extra: str) -> SimpleNamespace:
    return SimpleNamespace(units=units, nano=nano, **extra)


def _account(equity: str, pnl: str = "0", positions: dict[str, Position] | None = None) -> AccountState:
    return AccountState("a1", Decimal(equity), Decimal(equity), positions=positions or {}, daily_pnl=Decimal(pnl))


class KillSwitchScopeTests(unittest.TestCase):
    def _run_kill_switch(self, order_type: OrderType) -> PaperBroker:
        broker = PaperBroker()
        for ticker in ("OWN", "OTHER"):
            broker.register_instrument(InstrumentInfo(f"u-{ticker}", "", ticker, "TQBR"))
            broker.place_order(OrderRequest(f"u-{ticker}", OrderSide.BUY, 5))
            broker.place_order(OrderRequest(f"u-{ticker}", OrderSide.BUY, 1, OrderType.LIMIT, Decimal("1")))
        risk = RiskManager(RiskConfig(enforce_schedule=False))
        risk._kill_switch_active = True
        with tempfile.TemporaryDirectory() as tmp:
            TradingEngine(AbstractStubStrategy(), broker, risk, EngineConfig("OWN", "TQBR", order_type=order_type, state_dir=tmp)).run_once()
        return broker

    def test_liquidates_only_own_instrument_for_any_order_type(self) -> None:
        for order_type in OrderType:
            with self.subTest(order_type=order_type):
                broker = self._run_kill_switch(order_type)
                self.assertEqual({u: p.quantity_lots for u, p in broker.get_account_state().positions.items()}, {"u-OTHER": 5})
                self.assertEqual([o.instrument_id for o in broker.get_open_orders()], ["u-OTHER"])


class RoubleCashTests(unittest.TestCase):
    def test_rouble_cash_is_not_a_position_but_futures_are(self) -> None:
        client = MagicMock()
        client.operations.get_portfolio.return_value = SimpleNamespace(
            total_amount_portfolio=_money(5000, currency="rub"),
            positions=[
                SimpleNamespace(instrument_uid="u-rub", figi="RUB000UTSTOM", ticker="RUB000UTSTOM", instrument_type="currency", quantity=_money(5000, 550000000)),
                SimpleNamespace(instrument_uid="u-fut", figi="f", ticker="BTCUSDperpA", instrument_type="futures", quantity=_money(3)),
            ],
        )
        client.operations.get_positions.return_value = SimpleNamespace(securities=[], futures=[], limits_loading_in_progress=False)
        broker = TInvestBroker(token="t", account_id="a1", client_factory=lambda: nullcontext(client), sdk_module=MagicMock())
        broker._uid_lot_cache["u-fut"] = InstrumentInfo("u-fut", "f", "BTCUSDperpA", "SPBDMFUT", instrument_type="futures")
        self.assertEqual({u: p.quantity_lots for u, p in broker.get_account_state().positions.items()}, {"u-fut": 3})


class UnfundedAccountTests(unittest.TestCase):
    def test_never_funded_account_does_not_latch_and_does_not_trade(self) -> None:
        risk = RiskManager(RiskConfig(enforce_schedule=False))
        decision = risk.evaluate(TargetWeight("u1", Decimal("1")), _account("0"), Decimal("0"))
        self.assertFalse(decision.approved)
        self.assertFalse(risk.kill_switch_active)

    def test_wiped_out_account_still_triggers(self) -> None:
        for account in (_account("0", "-1000"), _account("-5", "0", {"u1": Position("u1", quantity_lots=1)})):
            self.assertIsNotNone(RiskManager().check_daily_loss(account))


class FuturesConfirmationTests(unittest.TestCase):
    def test_live_futures_boards_require_margin_confirmation(self) -> None:
        base = ["--mode", "live", "--confirm-live", "--account-id", "a", "--ticker", "T", "--strategy", "stub", "--state-dir", "s", "--class-code"]
        parser = build_parser()
        for code in ("SPBFUT", "SPBDMFUT"):
            args = parser.parse_args([*base, code])
            args.confirm_margin_trade = False
            with self.subTest(code=code), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                validate_args(parser, args)
        validate_args(parser, parser.parse_args([*base, "TQBR"]))


if __name__ == "__main__":
    unittest.main()

"""An order that was not sent, or whose fate is unknown, must not block trading or the kill-switch."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from contextlib import nullcontext
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace as NS
from typing import Any
from unittest.mock import MagicMock, patch

from t_invest_bot import cli
from t_invest_bot.broker.base import OrderNotSentError
from t_invest_bot.broker.paper import PaperBroker
from t_invest_bot.broker.tinvest.broker import TInvestBroker
from t_invest_bot.engine import EngineConfig, TradingEngine
from t_invest_bot.execution import liquidate_all_positions
from t_invest_bot.models import AccountState, Bar, InstrumentInfo, OrderRequest, OrderResult, OrderSide, OrderStatus, OrderType, Position, TargetWeight
from t_invest_bot.risk import RiskConfig, RiskManager
from t_invest_bot.strategy.base import AbstractStubStrategy
from t_invest_bot.time_utils import datetime, timezone

UID = "11111111-2222-3333-4444-555555555555"
SDK = NS(
    CandleInterval=MagicMock(),
    OrderDirection=NS(ORDER_DIRECTION_BUY="BUY", ORDER_DIRECTION_SELL="SELL"),
    OrderType=NS(ORDER_TYPE_MARKET="MARKET", ORDER_TYPE_LIMIT="LIMIT"),
    OrderIdType=NS(ORDER_ID_TYPE_REQUEST="REQUEST"),
    InstrumentIdType=NS(INSTRUMENT_ID_TYPE_UID="UID", INSTRUMENT_ID_TYPE_TICKER="TICKER", INSTRUMENT_ID_TYPE_FIGI="FIGI"),
)


def _q(value: Any, **extra: Any) -> NS:
    return NS(units=int(Decimal(str(value))), nano=0, **extra)


class FakeApi:
    """Stateful T-Invest API with one futures position and one injected failure."""

    def __init__(self, lots: int, daily_yield: int, failure: str) -> None:
        self.lots, self.daily_yield, self.failure = lots, daily_yield, failure
        self.sent: list[int] = []
        self.known: dict[str, NS] = {}
        self.users = self.operations = self.orders = self.market_data = self.instruments = self

    def _fail(self, stage: str) -> bool:
        if self.failure != stage:
            return False
        self.failure = ""
        return True

    def get_portfolio(self, account_id: str) -> NS:
        row = NS(instrument_uid=UID, figi="F", ticker="BTC", instrument_type="futures", quantity=_q(self.lots), current_price=_q(100))
        return NS(total_amount_portfolio=_q(100000, currency="rub"), daily_yield=_q(self.daily_yield), positions=[row] if self.lots else [])

    def get_positions(self, account_id: str) -> NS:
        return NS(securities=[], futures=[], limits_loading_in_progress=False)

    def get_instrument_by(self, **_kw: Any) -> NS:
        return NS(instrument=NS(uid=UID, figi="F", ticker="BTC", class_code="SPBDMFUT", currency="rub", lot=1, instrument_type="futures"))

    def get_futures_margin(self, instrument_id: str) -> NS:
        return NS(min_price_increment=_q(1), min_price_increment_amount=_q(1))

    def get_orders(self, account_id: str) -> NS:
        return NS(orders=[])

    def get_trading_status(self, instrument_id: str) -> NS:
        if self._fail("status_timeout"):
            raise RuntimeError("DEADLINE_EXCEEDED")
        status = "BREAK_IN_TRADING" if self._fail("break") else "NORMAL_TRADING"
        return NS(api_trade_available_flag=True, market_order_available_flag=True, limit_order_available_flag=True, trading_status=status)

    def get_max_lots(self, account_id: str, instrument_id: str) -> NS:
        if self._fail("max_lots_timeout"):
            raise RuntimeError("DEADLINE_EXCEEDED")
        lim = NS(buy_max_lots=9999, buy_max_market_lots=9999, sell_max_lots=9999, sell_max_market_lots=9999)
        return NS(buy_limits=lim, buy_margin_limits=lim, sell_limits=lim, sell_margin_limits=lim)

    def post_order(self, **kw: Any) -> NS:
        if self._fail("post_lost"):
            raise RuntimeError("DEADLINE_EXCEEDED")
        signed = kw["quantity"] if kw["direction"] == "BUY" else -kw["quantity"]
        self.lots += signed
        self.sent.append(signed)
        resp = NS(order_id=f"ex-{len(self.sent)}", instrument_uid=UID, direction=kw["direction"], lots_requested=kw["quantity"], lots_executed=kw["quantity"], executed_order_price=_q(100), execution_report_status="FILL")
        self.known[kw["order_id"]] = resp
        if self._fail("post_executed"):
            raise RuntimeError("DEADLINE_EXCEEDED")
        return resp

    def get_order_state(self, account_id: str, order_id: str, order_id_type: str = "") -> NS:
        if order_id not in self.known:
            raise RuntimeError("NOT_FOUND")
        return self.known[order_id]

    def get_candles(self, **_kw: Any) -> NS:
        return NS(candles=[NS(time=datetime(2026, 12, 21, 8, tzinfo=timezone.utc), open=_q(100), high=_q(100), low=_q(100), close=_q(100), volume=1, is_complete=True)])

    def get_order_book(self, **_kw: Any) -> NS:
        return NS(orderbook_ts=datetime.now(timezone.utc), bids=[], asks=[], last_price=_q(100))


class _TargetStrategy(AbstractStubStrategy):
    def on_bar(self, bar: Bar, context: Any) -> TargetWeight:
        return TargetWeight(UID, Decimal("0.1"))


FAILURES = ("break", "status_timeout", "max_lots_timeout", "post_lost", "post_executed")


class RecoveryTests(unittest.TestCase):
    def _run_steps(self, api: FakeApi, strategy_cls: type[AbstractStubStrategy], steps: int = 4, step_seconds: int = 60) -> tuple[list[str], dict[str, Any]]:
        """Run steps with a process restart between them, `step_seconds` apart."""
        outcomes: list[str] = []
        with tempfile.TemporaryDirectory() as tmp, patch("t_invest_bot.engine_state.time") as clock:
            for step in range(steps):
                clock.time.return_value = 1_000_000.0 + step * step_seconds
                broker = TInvestBroker(token="t", account_id="a1", sandbox=False, confirm_live=True, confirm_margin_trade=True, client_factory=lambda: nullcontext(api), sdk_module=SDK)
                risk = RiskManager(RiskConfig(enforce_schedule=False, max_daily_loss_pct=Decimal("0.05")))
                strategy = strategy_cls()
                engine = TradingEngine(strategy, broker, risk, EngineConfig("BTC", "SPBDMFUT", state_dir=tmp, fail_closed_state=True))
                if step == 0:
                    engine._state_store.save(strategy, risk, None, "a1")
                try:
                    engine.run_once()
                    outcomes.append("ok")
                except Exception as exc:
                    outcomes.append(type(exc).__name__)
            state = json.loads(next(Path(tmp).glob("*.json")).read_text(encoding="utf-8"))
        return outcomes, state

    def test_kill_switch_closes_once_after_any_first_failure(self) -> None:
        for failure in FAILURES:
            with self.subTest(failure=failure):
                api = FakeApi(-108, -6000, failure)
                outcomes, state = self._run_steps(api, AbstractStubStrategy)
                self.assertNotEqual(outcomes[0], "ok")
                self.assertEqual((api.lots, api.sent), (0, [108]))
                self.assertEqual(state["pending_client_order_id"], "")

    def test_kill_switch_retries_at_once_when_order_was_not_sent(self) -> None:
        for failure in ("break", "status_timeout", "max_lots_timeout"):
            with self.subTest(failure=failure):
                api = FakeApi(-108, -6000, failure)
                self._run_steps(api, AbstractStubStrategy, steps=2, step_seconds=1)
                self.assertEqual((api.lots, api.sent), (0, [108]))

    def test_rebalance_trades_once_after_any_transient_failure(self) -> None:
        for failure in FAILURES[1:]:
            with self.subTest(failure=failure):
                api = FakeApi(0, 0, failure)
                _, state = self._run_steps(api, _TargetStrategy)
                self.assertEqual((api.lots, api.sent), (100, [100]))
                self.assertFalse(state["reject_circuit_breaker"])

    def test_kill_switch_works_after_failed_rebalance(self) -> None:
        api = FakeApi(-108, 0, "post_lost")
        with patch.object(FakeApi, "get_portfolio", autospec=True, side_effect=FakeApi.get_portfolio) as portfolio:
            original = portfolio.side_effect

            def lose_money_after_failure(self_: FakeApi, account_id: str) -> NS:
                if not self_.failure:
                    self_.daily_yield = -6000
                return original(self_, account_id)

            portfolio.side_effect = lose_money_after_failure
            self._run_steps(api, _TargetStrategy)
        self.assertEqual((api.lots, api.sent), (0, [108]))

    def test_unknown_order_blocks_new_orders_during_grace_period(self) -> None:
        api = FakeApi(-108, -6000, "post_lost")
        outcomes, state = self._run_steps(api, AbstractStubStrategy, steps=3, step_seconds=10)
        self.assertEqual(api.sent, [])
        self.assertNotEqual(state["pending_client_order_id"], "")
        self.assertEqual(outcomes[1:], ["RuntimeError"] * 2)

    def test_not_sent_error_is_raised_only_before_post(self) -> None:
        for failure, not_sent in (("status_timeout", True), ("post_lost", False)):
            api = FakeApi(0, 0, failure)
            broker = TInvestBroker(token="t", account_id="a1", client_factory=lambda: nullcontext(api), sdk_module=SDK)
            with self.subTest(failure=failure), self.assertRaises(RuntimeError) as ctx:
                broker.place_order(OrderRequest(UID, OrderSide.BUY, 1))
            self.assertEqual(isinstance(ctx.exception, OrderNotSentError), not_sent)


class LiquidationChunkTests(unittest.TestCase):
    def test_chunk_limit_is_requested_for_market_orders(self) -> None:
        broker = MagicMock()
        broker.get_open_orders.return_value = []
        broker.get_max_order_lots.return_value = 10
        broker.place_order.return_value = OrderResult("o", UID, OrderSide.SELL, 1, 1, Decimal("1"), OrderStatus.FILLED)
        broker.get_account_state.return_value = AccountState("a", Decimal("1"), Decimal("1"))
        liquidate_all_positions(broker, AccountState("a", Decimal("1"), Decimal("1"), positions={UID: Position(UID, quantity_lots=1)}))
        self.assertEqual(broker.get_max_order_lots.call_args.args[3], OrderType.MARKET)


class ResetKillSwitchTests(unittest.TestCase):
    def _reset(self, ticker_with_exposure: str, order: OrderRequest) -> int:
        broker = PaperBroker()
        for ticker in ("OWN", "OTHER"):
            broker.register_instrument(InstrumentInfo(f"u-{ticker}", "", ticker, "TQBR"))
        broker.place_order(order)
        self.assertIn(ticker_with_exposure, order.instrument_id)
        with tempfile.TemporaryDirectory() as tmp, patch.object(cli, "build_broker", return_value=broker), contextlib.redirect_stderr(io.StringIO()):
            try:
                return cli.main(["--mode", "paper", "--ticker", "OWN", "--class-code", "TQBR", "--state-dir", tmp, "--reset-kill-switch"])
            except SystemExit as exc:
                return int(exc.code or 0)

    def test_only_own_position_or_order_blocks_reset(self) -> None:
        for ticker, expected in (("OWN", 2), ("OTHER", 0)):
            position = OrderRequest(f"u-{ticker}", OrderSide.BUY, 1)
            resting = OrderRequest(f"u-{ticker}", OrderSide.BUY, 1, OrderType.LIMIT, Decimal("1"))
            for order in (position, resting):
                with self.subTest(ticker=ticker, order_type=order.order_type):
                    self.assertEqual(self._reset(ticker, order), expected)


if __name__ == "__main__":
    unittest.main()

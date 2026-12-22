"""Regression tests for production gRPC deadlines, closed-market resilience, and shutdown budgets."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from t_invest_bot.broker.base import BrokerError
from t_invest_bot.broker.tinvest.sdk import _build_deadline_interceptor, _deadline_for_method, rpc_deadline_budget
from t_invest_bot.engine import EngineConfig, TradingEngine
from t_invest_bot.execution import liquidate_all_positions, poll_expected_lots, rebalance_to_weight
from t_invest_bot.models import AccountState, Bar, InstrumentInfo, OrderBookSnapshot, OrderResult, OrderSide, OrderStatus, OrderType, Position
from t_invest_bot.risk import RiskConfig, RiskManager
from t_invest_bot.strategy.base import AbstractStubStrategy


class Round28FixesTests(unittest.TestCase):
    def _make_engine(self, broker: MagicMock, tmp: str) -> TradingEngine:
        return TradingEngine(
            AbstractStubStrategy(),
            broker,
            RiskManager(RiskConfig(enforce_schedule=True, schedule_profile="spb_crypto")),
            EngineConfig("BTCUSDperpA", class_code="SPBDMFUT", state_dir=tmp, fail_closed_state=True, poll_interval_seconds=0.001),
        )

    def test_deadlines_and_rpc_budget_clamping_including_explicit_timeout(self) -> None:
        self.assertEqual(_deadline_for_method("/MarketDataService/GetCandles"), 5.0)
        self.assertEqual(_deadline_for_method("/MarketDataService/GetOrderBook"), 3.0)
        self.assertEqual(_deadline_for_method("/OrdersService/GetOrderState"), 3.0)
        self.assertEqual(_deadline_for_method("/OperationsService/GetPortfolio"), 5.0)
        self.assertEqual(_deadline_for_method("/InstrumentsService/GetFuturesMargin"), 5.0)
        self.assertEqual(_deadline_for_method("/UnknownService/SomeCall"), 5.0)
        interceptor = _build_deadline_interceptor()
        seen: list[float] = []
        mk = lambda m, t: SimpleNamespace(method=m, timeout=t, _replace=lambda **kw: mk(m, kw["timeout"]))
        with rpc_deadline_budget(time.monotonic() + 0.4):
            interceptor.intercept_unary_unary(lambda d, _r: seen.append(d.timeout), mk("/OrdersService/GetOrderState", None), None)
            interceptor.intercept_unary_unary(lambda d, _r: seen.append(d.timeout), mk("/OrdersService/PostOrder", 10.0), None)
        self.assertTrue(0.05 <= seen[0] <= 0.5)
        self.assertTrue(0.05 <= seen[1] <= 0.5)

    def test_closed_market_survives_schedule_and_margin_rpc_failures_and_saves_state(self) -> None:
        broker = MagicMock()
        broker.get_account_state.return_value = AccountState("a1", Decimal("1000"), Decimal("1000"), "RUB", {})
        broker.get_instrument.side_effect = [
            InstrumentInfo("u1", "f1", "BTCUSDperpA", "SPBDMFUT", exchange="spb_future"),
            RuntimeError("GetFuturesMargin DEADLINE_EXCEEDED"),
        ]
        broker.is_trading_open.side_effect = RuntimeError("TradingSchedules DEADLINE_EXCEEDED")
        broker.get_orderbook.side_effect = BrokerError("Stale orderbook: 1970-01-01T00:00:00+00:00")
        with tempfile.TemporaryDirectory() as tmp:
            eng = self._make_engine(broker, tmp)
            eng._state_store.save(eng.strategy, eng.risk_manager, None, "a1")
            eng.run_loop(max_iterations=12)
            self.assertEqual(broker.get_instrument.call_count, 1)
            broker.get_candles.assert_not_called()
            broker.get_orderbook.assert_not_called()
            hb = Path(tmp, "heartbeat")
            self.assertTrue(hb.exists())
            self.assertIsNotNone(datetime.fromisoformat(hb.read_text(encoding="utf-8")))
            saved = json.loads(Path(tmp, "stub_BTCUSDperpA_SPBDMFUT.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["account_id"], "a1")
            self.assertFalse(saved["kill_switch_active"])
            self.assertEqual(saved["config_fingerprint"], eng._config_fp)

    def test_first_get_instrument_failure_fails_closed_without_crash_loop(self) -> None:
        broker = MagicMock()
        broker.get_account_state.return_value = AccountState("a1", Decimal("1000"), Decimal("1000"), "RUB", {})
        broker.get_instrument.side_effect = RuntimeError("GetFuturesMargin DEADLINE_EXCEEDED")
        broker.is_trading_open.return_value = None
        with tempfile.TemporaryDirectory() as tmp:
            eng = self._make_engine(broker, tmp)
            eng._state_store.save(eng.strategy, eng.risk_manager, None, "a1")
            eng.run_loop(max_iterations=12)
            self.assertEqual(broker.get_instrument.call_count, 12)
            broker.get_candles.assert_not_called()
            broker.get_orderbook.assert_not_called()
            broker.place_order.assert_not_called()
            self.assertTrue(Path(tmp, "heartbeat").exists())

    def test_closed_to_open_transition_refreshes_instrument(self) -> None:
        inst = InstrumentInfo("u1", "f1", "BTCUSDperpA", "SPBDMFUT", exchange="spb_future")
        bar = Bar(datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc), Decimal("100"), Decimal("101"), Decimal("99"), Decimal("100"), 1, True)
        broker = MagicMock()
        broker.get_account_state.return_value = AccountState("a1", Decimal("1000"), Decimal("1000"), "RUB", {})
        broker.get_instrument.return_value = inst
        broker.get_candles.return_value = [bar]
        broker.get_orderbook.return_value = OrderBookSnapshot("u1", bar.timestamp, [], [])
        broker.is_trading_open.side_effect = [False, True, True]
        with tempfile.TemporaryDirectory() as tmp:
            eng = self._make_engine(broker, tmp)
            eng._state_store.save(eng.strategy, eng.risk_manager, None, "a1")
            self.assertIsNone(eng.step())
            self.assertEqual(broker.get_instrument.call_count, 1)
            broker.get_candles.assert_not_called()
            self.assertIsNone(eng.step())
            self.assertEqual(broker.get_instrument.call_count, 2)
            broker.get_candles.assert_called_once()
            broker.get_orderbook.assert_called_once()

    def test_closed_market_reconciles_unknown_and_partial_terminal(self) -> None:
        for res, expect_breaker in (
            (OrderResult("o1", "u1", OrderSide.BUY, 2, 0, None, OrderStatus.UNKNOWN), True),
            (OrderResult("o2", "u1", OrderSide.BUY, 2, 1, Decimal("100"), OrderStatus.CANCELLED), False),
        ):
            broker = MagicMock()
            acc = AccountState("a1", Decimal("1000"), Decimal("1000"), "RUB", {"u1": Position("u1", "BTCUSDperpA", 1, Decimal("100"), Decimal("100"))})
            broker.get_account_state.return_value = acc
            broker.get_instrument.return_value = InstrumentInfo("u1", "f1", "BTCUSDperpA", "SPBDMFUT", exchange="spb_future")
            broker.is_trading_open.return_value = False
            broker.get_order_state.return_value = res
            with tempfile.TemporaryDirectory() as tmp:
                eng = self._make_engine(broker, tmp)
                eng._state_store.pending_order_id = res.order_id
                eng._state_store.pending_pre_lots = 0
                eng._state_store.save(eng.strategy, eng.risk_manager, None, "a1")
                out = eng.step()
                self.assertEqual(out.order_id, res.order_id)
                self.assertEqual(eng._state_store.reject_circuit_breaker, expect_breaker)
                broker.get_orderbook.assert_not_called()

    def test_stop_event_blocks_rebalance_chunks_and_liquidate_submit(self) -> None:
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR", lot=1)
        acc0 = AccountState("a1", Decimal("100"), Decimal("100"), "RUB", {})
        acc_pos = AccountState("a1", Decimal("100"), Decimal("100"), "RUB", {"u1": Position("u1", "SBER", 3, Decimal("10"), Decimal("10"))})
        broker = MagicMock()
        broker.get_max_order_lots.return_value = 1
        stop = threading.Event()
        stop.set()
        self.assertIsNone(poll_expected_lots(broker, "u1", 1, deadline=time.monotonic() + 5.0, stop_event=stop))
        with self.assertRaises(RuntimeError):
            rebalance_to_weight(broker, inst, acc0, Decimal("10"), Decimal("0.5"), OrderType.MARKET, stop_event=stop)
        broker.place_order.assert_not_called()
        mid_stop = threading.Event()
        broker2 = MagicMock()
        broker2.get_max_order_lots.return_value = 1
        broker2.place_order.side_effect = lambda r: (mid_stop.set(), OrderResult("o1", "u1", r.side, 1, 1, Decimal("10"), OrderStatus.FILLED))[1]
        with self.assertRaises(RuntimeError):
            rebalance_to_weight(broker2, inst, acc0, Decimal("10"), Decimal("0.5"), OrderType.MARKET, stop_event=mid_stop)
        self.assertEqual(broker2.place_order.call_count, 1)
        liq_stop = threading.Event()
        broker3 = MagicMock()
        broker3.get_open_orders.side_effect = lambda _uid: (liq_stop.set(), [])[1]
        with self.assertRaises(RuntimeError):
            liquidate_all_positions(broker3, acc_pos, stop_event=liq_stop)
        broker3.place_order.assert_not_called()
        cb_stop = threading.Event()
        broker_cb = MagicMock()
        broker_cb.get_max_order_lots.return_value = 100
        with self.assertRaises(RuntimeError):
            rebalance_to_weight(broker_cb, inst, acc0, Decimal("10"), Decimal("0.1"), OrderType.MARKET, stop_event=cb_stop, on_cid=lambda *_: cb_stop.set())
        broker_cb.place_order.assert_not_called()
        cb_liq_stop = threading.Event()
        broker_cb_liq = MagicMock()
        broker_cb_liq.get_open_orders.return_value = []
        with self.assertRaises(RuntimeError):
            liquidate_all_positions(broker_cb_liq, acc_pos, stop_event=cb_liq_stop, on_cid=lambda *_: cb_liq_stop.set())
        broker_cb_liq.place_order.assert_not_called()
        broker4 = MagicMock()
        broker4.get_open_orders.return_value = [OrderResult("o1", "u1", OrderSide.BUY, 1, 0, None, OrderStatus.NEW)]
        broker4.get_order_state.return_value = OrderResult("o1", "u1", OrderSide.BUY, 1, 0, None, OrderStatus.NEW)
        with tempfile.TemporaryDirectory() as tmp:
            eng = self._make_engine(broker4, tmp)
            t0 = time.monotonic()
            with self.assertRaises(RuntimeError):
                eng._liquidate(AccountState("a1", Decimal("1000"), Decimal("1000"), "RUB", {}, daily_pnl=Decimal("-100")), budget_seconds=0.05)
            self.assertLess(time.monotonic() - t0, 1.0)


if __name__ == "__main__":
    unittest.main()

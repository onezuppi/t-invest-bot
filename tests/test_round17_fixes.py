from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from t_invest_bot.broker.base import BrokerError, PreSubmitBrokerError
from t_invest_bot.broker.paper import PaperBrokerConfig
from t_invest_bot.broker.paper_market import synthesize_bars
from t_invest_bot.broker.tinvest.limits import assert_max_lots, fetch_fx_rate
from t_invest_bot.broker.tinvest.orders import assert_tradable
from t_invest_bot.engine import EngineConfig, TradingEngine
from t_invest_bot.engine_state import EngineStateStore
from t_invest_bot.execution import resolve_fx_rate
from t_invest_bot.models import AccountState, Bar, InstrumentInfo, OrderBookSnapshot, OrderRequest, OrderResult, OrderSide, OrderStatus, OrderType, Position, TargetWeight
from t_invest_bot.risk import RiskConfig, RiskManager
from t_invest_bot.schedule import is_exchange_open, schedule_days_remaining
from t_invest_bot.strategy.base import Strategy


class _ConstStrat(Strategy):
    name = "const17"
    timeframe = "1h"
    def on_bar(self, bar: Bar, context: object) -> TargetWeight:
        return TargetWeight(context.instrument.uid, Decimal("0.5"), "hold")


class Round17FixesTests(unittest.TestCase):
    def test_os_advisory_lock_recovers_stale_lockfile_and_blocks_live_holder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "s1_SBER.json.lock").write_text("999999", encoding="utf-8")
            s1 = EngineStateStore(tmp, "s1", "SBER")
            s1.acquire_lock()
            s2 = EngineStateStore(tmp, "s1", "SBER")
            with self.assertRaises(RuntimeError):
                s2.acquire_lock()
            s1.release_lock()
            s2.acquire_lock()
            s2.release_lock()

    def test_reconcile_filled_verifies_position_or_trips_breaker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR", lot=1)
            bar = Bar(datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc), Decimal("100"), Decimal("101"), Decimal("99"), Decimal("100"), 10, True)
            acc_flat = AccountState("acc", Decimal("1000"), Decimal("1000"), "RUB", {})
            broker = MagicMock()
            broker.get_account_state.return_value = acc_flat
            broker.get_instrument.return_value = inst
            broker.get_candles.return_value = [bar]
            broker.get_orderbook.return_value = OrderBookSnapshot("u1", bar.timestamp, [], [])
            broker.get_order_state.return_value = OrderResult("o1", "u1", OrderSide.BUY, 2, 2, Decimal("100"), OrderStatus.FILLED)
            eng = TradingEngine(_ConstStrat(), broker, RiskManager(RiskConfig(enforce_schedule=False)), EngineConfig("SBER", state_dir=tmp, fail_closed_state=True))
            eng._state_store.pending_order_id = "o1"
            eng._state_store.pending_pre_lots = 0
            eng._state_store.save(eng.strategy, eng.risk_manager, None, "acc")
            with self.assertRaises(RuntimeError):
                eng.step()
            self.assertTrue(eng._state_store.reject_circuit_breaker)

    def test_synthesize_bars_ends_on_closed_bar_and_paper_config_validates(self) -> None:
        bars = synthesize_bars("1h", 5, Decimal("100"))
        now = datetime.now(timezone.utc)
        self.assertTrue(all(b.is_complete and b.timestamp + timedelta(hours=1) <= now for b in bars))
        with self.assertRaises(ValueError):
            PaperBrokerConfig(initial_cash=Decimal("0"))
        with self.assertRaises(ValueError):
            PaperBrokerConfig(spread_bps=Decimal("-1"))

    def test_fail_closed_api_flag_zero_max_lots_and_empty_fx(self) -> None:
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR", currency="", notional_currency="")
        client = MagicMock()
        client.market_data.get_trading_status.return_value = SimpleNamespace(limit_order_available_flag=True, market_order_available_flag=True, trading_status="SESSION_OPEN")
        with self.assertRaises(PreSubmitBrokerError):
            assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.MARKET), inst, sandbox=False)
        client.orders.get_max_lots.return_value = SimpleNamespace(buy_limits=SimpleNamespace(buy_max_market_lots=0, buy_max_lots=5), buy_margin_limits=None)
        with self.assertRaises(PreSubmitBrokerError):
            assert_max_lots(client, SimpleNamespace(), "acc", OrderRequest("u1", OrderSide.BUY, 1, OrderType.MARKET))
        with self.assertRaises(BrokerError):
            fetch_fx_rate(client, "", "RUB")
        with self.assertRaises(ValueError):
            resolve_fx_rate(client, inst, AccountState("a", Decimal("10"), Decimal("10"), "", {}))

    def test_custom_overnight_closed_dates_and_calendar_days_remaining(self) -> None:
        closed = frozenset({date(2026, 1, 2)})
        self.assertTrue(is_exchange_open(datetime(2026, 1, 2, 1, 0), "custom", time(22, 0), time(2, 0), (0, 1, 2, 3, 4, 5, 6), closed))
        self.assertFalse(is_exchange_open(datetime(2026, 1, 3, 1, 0), "custom", time(22, 0), time(2, 0), (0, 1, 2, 3, 4, 5, 6), closed))
        self.assertGreater(schedule_days_remaining(date(2026, 6, 1)), 365)

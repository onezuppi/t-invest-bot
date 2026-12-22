"""Regression tests for Round 6 review findings."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from t_invest_bot.broker.base import BrokerError
from t_invest_bot.broker.paper import PaperBroker
from t_invest_bot.broker.tinvest.orders import assert_tradable
from t_invest_bot.emulator.runner import run_emulation
from t_invest_bot.engine import EngineConfig, TradingEngine
from t_invest_bot.engine_state import EngineStateStore
from t_invest_bot.models import Bar, InstrumentInfo, OrderRequest, OrderResult, OrderSide, OrderStatus, OrderType, StrategyContext, TargetWeight
from t_invest_bot.risk import RiskConfig, RiskManager
from t_invest_bot.strategy.base import Strategy


class _TradingStatus(Enum):
    SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING = 1
    def __str__(self) -> str:
        return str(self.value)


class Round6FixesTests(unittest.TestCase):
    def test_assert_tradable_catches_sdk_enum_not_available(self) -> None:
        client = MagicMock()
        client.market_data.get_trading_status.return_value = SimpleNamespace(
            api_trade_available_flag=True, market_order_available_flag=True,
            only_best_price=False, trading_status=_TradingStatus.SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING,
        )
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR")
        with self.assertRaises(BrokerError):
            assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.MARKET), inst, sandbox=False)

    def test_state_store_with_class_code_ignores_legacy_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "strat_SBER.json").write_text('{"schema_version": 2, "account_id": "a", "last_target_weight": "0.5"}', encoding="utf-8")
            store = EngineStateStore(tmp, "strat", "SBER", class_code="SPBX")
            self.assertIsNone(store.load(MagicMock(), RiskManager(), expected_account_id="a"))

    def test_emulator_kill_switch_triggers_without_pending_signal(self) -> None:
        t0 = datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc)
        bars = [
            Bar(t0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 1),
            Bar(t0 + timedelta(hours=1), Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 1),
            Bar(t0 + timedelta(hours=2), Decimal("50"), Decimal("50"), Decimal("50"), Decimal("50"), 1),
        ]

        class _EnterOnce(Strategy):
            name, timeframe = "enter-once", "1h"
            def on_bar(self, bar: Bar, context: StrategyContext) -> TargetWeight | None:
                return TargetWeight(context.instrument.uid, Decimal("1.0")) if bar.timestamp == t0 else None

        rep = run_emulation(bars, _EnterOnce(), warmup_bars=0, initial_cash=Decimal("10000"), spread_bps=Decimal("0"), max_daily_loss_pct=Decimal("0.05"))
        self.assertEqual(rep.final_weight, 0.0)

    def test_engine_deduplicates_bar_and_reconciles_by_request_id(self) -> None:
        broker = PaperBroker()
        inst = broker.get_instrument("SBER", "TQBR")
        t0 = datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc)
        broker.seed_bars(inst.uid, [Bar(t0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 1)])
        calls = {"on_bar": 0, "place": 0, "req_lookup": 0}

        class _Strat(Strategy):
            name, timeframe = "dedup", "1h"
            def on_bar(self, bar: Bar, context: StrategyContext) -> TargetWeight | None:
                calls["on_bar"] += 1
                return TargetWeight(context.instrument.uid, Decimal("0.5"))

        orig_place = broker.place_order
        def flaky_place(req: OrderRequest) -> OrderResult:
            calls["place"] += 1
            if calls["place"] == 1:
                orig_place(req)
                raise RuntimeError("response lost")
            return orig_place(req)

        orig_get_state = broker.get_order_state
        def spy_get_state(oid: str, by_request_id: bool = False) -> OrderResult | None:
            if by_request_id:
                calls["req_lookup"] += 1
            return orig_get_state(oid, by_request_id=by_request_id)

        broker.place_order = flaky_place  # type: ignore[method-assign]
        broker.get_order_state = spy_get_state  # type: ignore[method-assign]
        with tempfile.TemporaryDirectory() as tmp:
            eng = TradingEngine(_Strat(), broker, RiskManager(RiskConfig(enforce_schedule=False)), EngineConfig("SBER", "TQBR", state_dir=tmp))
            with self.assertRaises(RuntimeError):
                eng.step()
            eng.step()
        self.assertEqual(calls["on_bar"], 1)
        self.assertEqual(calls["place"], 1)
        self.assertEqual(calls["req_lookup"], 1)


if __name__ == "__main__":
    unittest.main()

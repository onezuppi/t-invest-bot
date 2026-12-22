"""Tests for production readiness: futures sizing, kill-switch, schedule/holidays, and loop resilience."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import patch

from t_invest_bot.broker.base import BrokerError
from t_invest_bot.broker.paper import PaperBroker
from t_invest_bot.broker.tinvest import TInvestBroker
from t_invest_bot.emulator import run_emulation
from t_invest_bot.engine import EngineConfig, TradingEngine
from t_invest_bot.engine_state import EngineStateStore
from t_invest_bot.models import Bar, InstrumentInfo, OrderRequest, OrderSide, StrategyContext, TargetWeight
from t_invest_bot.risk import RiskConfig, RiskManager
from t_invest_bot.strategy.base import Strategy
from test_tsmom_b237 import _make_bars


class _OneShotSignalStrategy(Strategy):
    def __init__(self) -> None:
        self._sent = False

    @property
    def name(self) -> str:
        return "oneshot"

    @property
    def timeframe(self) -> str:
        return "1h"

    def on_bar(self, bar: Bar, context: StrategyContext) -> TargetWeight | None:
        if not self._sent:
            self._sent = True
            return TargetWeight(instrument_id=context.instrument.uid, weight=Decimal("0.5"), reason="enter")
        return None


class _FlakyBroker(PaperBroker):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def get_candles(self, instrument_id: str, timeframe: str, lookback_bars: int) -> list[Bar]:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("transient gRPC UNAVAILABLE")
        return super().get_candles(instrument_id, timeframe, lookback_bars)


class TestProdReadiness(unittest.TestCase):
    def test_futures_lot_notional_sizing(self) -> None:
        inst = InstrumentInfo(
            uid="fut-1",
            figi="FUT1",
            ticker="BTCUSDperp",
            class_code="SPBFUT",
            lot=1,
            min_price_increment=Decimal("1"),
            min_price_increment_amount=Decimal("0.1"),
            instrument_type="futures",
        )
        # Price 50000 pts * 0.1 RUB/pt = 5000 RUB per lot (even if lot=2)
        inst_lot2 = InstrumentInfo(
            uid="fut-2", figi="FUT2", ticker="BTCUSDperp", class_code="SPBFUT",
            lot=2, min_price_increment=Decimal("1"), min_price_increment_amount=Decimal("0.1"),
            instrument_type="futures",
        )
        self.assertEqual(inst.lot_notional(Decimal("50000")), Decimal("5000.0"))
        self.assertEqual(inst_lot2.lot_notional(Decimal("50000")), Decimal("5000.0"))

    def test_kill_switch_triggers_even_when_strategy_returns_none(self) -> None:
        broker = PaperBroker()
        inst = broker.get_instrument("SBER", "TQBR")
        broker.seed_bars(inst.uid, [
            Bar(datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc), Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 10)
        ])
        broker.place_order(OrderRequest(instrument_id=inst.uid, side=OrderSide.BUY, quantity_lots=5000))
        # Price drops 10% -> daily loss > 5%
        broker.push_bar(inst.uid, Bar(datetime(2026, 12, 18, 11, 0, tzinfo=timezone.utc), Decimal("90"), Decimal("90"), Decimal("90"), Decimal("90"), 10))
        rm = RiskManager(RiskConfig(max_daily_loss_pct=Decimal("0.05"), enforce_schedule=False))
        strat = _OneShotSignalStrategy()
        strat._sent = True  # returns None!
        engine = TradingEngine(strat, broker, rm, EngineConfig(ticker="SBER", class_code="TQBR"))
        res = engine.step()
        self.assertTrue(rm.kill_switch_active)
        self.assertIsNotNone(res)
        self.assertEqual(res.requested_lots, 5000)

    def test_rejected_off_hours_signal_retries_when_market_opens(self) -> None:
        from t_invest_bot.broker.paper import PaperBrokerConfig
        broker = PaperBroker(PaperBrokerConfig(spot_equivalent_futures=True))
        inst = broker.get_instrument("BTCUSDperp", "SPBFUT")
        # 00:00 UTC = 03:00 MSK (closed)
        broker.seed_bars(inst.uid, [
            Bar(datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc), Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 10)
        ])
        rm = RiskManager(RiskConfig(enforce_schedule=True, schedule_profile="spb_crypto"))
        strat = _OneShotSignalStrategy()
        with tempfile.TemporaryDirectory() as tmp:
            engine = TradingEngine(strat, broker, rm, EngineConfig(ticker="BTCUSDperp", class_code="SPBFUT", state_dir=tmp))
            with patch.object(rm, "is_within_schedule", side_effect=[True, False, True, True]):
                self.assertIsNone(engine.step())  # rejected off-hours
                broker.push_bar(inst.uid, Bar(datetime(2026, 12, 18, 4, 0, tzinfo=timezone.utc), Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 10))
                res = engine.step()
                self.assertIsNotNone(res)
                self.assertGreater(res.executed_lots, 0)

    def test_spb_crypto_and_moex_forts_2027_holidays(self) -> None:
        rm_spb = RiskManager(RiskConfig(enforce_schedule=True, schedule_profile="spb_crypto"))
        # Regular weekday 07:00 MSK (04:00 UTC) -> open
        self.assertTrue(rm_spb.is_within_schedule(datetime(2027, 2, 10, 4, 0, tzinfo=timezone.utc)))
        # Holiday 2027-02-23 at 08:00 MSK (05:00 UTC) -> closed (opens 10:00 MSK)
        self.assertFalse(rm_spb.is_within_schedule(datetime(2027, 2, 23, 5, 0, tzinfo=timezone.utc)))
        self.assertTrue(rm_spb.is_within_schedule(datetime(2027, 2, 23, 7, 0, tzinfo=timezone.utc)))

        rm_forts = RiskManager(RiskConfig(enforce_schedule=True, schedule_profile="moex_forts"))
        # 2027-01-02 closed all day on MOEX FORTS
        self.assertFalse(rm_forts.is_within_schedule(datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)))

    def test_run_loop_survives_transient_errors(self) -> None:
        broker = _FlakyBroker()
        rm = RiskManager(RiskConfig(enforce_schedule=False))
        strat = _OneShotSignalStrategy()
        engine = TradingEngine(strat, broker, rm, EngineConfig(ticker="SBER", poll_interval_seconds=0.01))
        engine.run_loop(max_iterations=2)
        self.assertEqual(broker.calls, 2)

    def test_emulator_no_same_bar_lookahead(self) -> None:
        bars = _make_bars(10, 100.0, 0.01)

        class _Bar6Strategy(Strategy):
            @property
            def name(self) -> str:
                return "bar6"

            @property
            def timeframe(self) -> str:
                return "1h"

            def on_bar(self, bar: Bar, context: StrategyContext) -> TargetWeight | None:
                if len(context.history) == 6:
                    return TargetWeight(instrument_id=context.instrument.uid, weight=Decimal("0.5"), reason="enter")
                return None

        rep = run_emulation(bars, _Bar6Strategy(), warmup_bars=5, initial_cash=Decimal("100000"))
        # Signal emitted on bar[5] (len==6), filled on bar[6] open (not bar[5])
        self.assertEqual(rep.events[0].timestamp, bars[6].timestamp)
        self.assertEqual(rep.signals_emitted, 1)

    def test_tinvest_live_requires_confirm_and_account_id(self) -> None:
        with self.assertRaises(BrokerError):
            TInvestBroker(token="t", sandbox=False, confirm_live=False, account_id="acc")
        with self.assertRaises(BrokerError):
            TInvestBroker(token="t", sandbox=False, confirm_live=True, account_id="")

    def test_corrupted_state_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = EngineStateStore(tmp, "oneshot", "SBER", fail_closed=True)
            store._state_file.write_text("{corrupt", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                store.load(_OneShotSignalStrategy(), RiskManager())


if __name__ == "__main__":
    unittest.main()

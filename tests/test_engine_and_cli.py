"""End-to-end tests for TradingEngine and CLI."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from t_invest_bot.broker.paper import PaperBroker, PaperBrokerConfig
from t_invest_bot.cli import main as cli_main
from t_invest_bot.engine import EngineConfig, TradingEngine
from t_invest_bot.models import Bar, OrderSide, OrderStatus, StrategyContext, TargetWeight
from t_invest_bot.risk import RiskConfig, RiskManager
from t_invest_bot.strategy.base import Strategy


class FixedTargetStrategy(Strategy):
    def __init__(self, target: Decimal, timeframe: str = "1h") -> None:
        self._target = target
        self._timeframe = timeframe
        self.started = False
        self.stopped = False

    @property
    def name(self) -> str:
        return "fixed-target"

    @property
    def timeframe(self) -> str:
        return self._timeframe

    def on_start(self, context: StrategyContext) -> None:
        self.started = True

    def on_bar(self, bar: Bar, context: StrategyContext) -> TargetWeight | None:
        return TargetWeight(instrument_id=context.instrument.uid, weight=self._target)

    def on_stop(self) -> None:
        self.stopped = True


class EngineAndCliTests(unittest.TestCase):
    def test_engine_end_to_end_with_paper_broker(self) -> None:
        broker = PaperBroker(
            PaperBrokerConfig(
                initial_cash=Decimal("100000"),
                spread_bps=Decimal("0"),
                slippage_bps=Decimal("0"),
                default_price=Decimal("100"),
            )
        )
        inst = broker.get_instrument("SBER", "TQBR")
        # 2026-12-16 12:00 UTC == 15:00 MSK
        bar_time = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        broker.seed_bars(
            inst.uid,
            [
                Bar(
                    timestamp=bar_time,
                    open=Decimal("100"),
                    high=Decimal("100"),
                    low=Decimal("100"),
                    close=Decimal("100"),
                    volume=1000,
                )
            ],
        )

        strategy = FixedTargetStrategy(target=Decimal("0.5"))
        engine = TradingEngine(
            strategy=strategy,
            broker=broker,
            risk_manager=RiskManager(RiskConfig(enforce_schedule=False)),
            config=EngineConfig(ticker="SBER", class_code="TQBR", poll_interval_seconds=0.01),
        )

        result = engine.run_once()
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result.status, OrderStatus.FILLED)
        self.assertEqual(result.side, OrderSide.BUY)
        self.assertEqual(result.executed_lots, 500)
        self.assertTrue(strategy.started)
        self.assertTrue(strategy.stopped)

        state = broker.get_account_state()
        self.assertEqual(state.positions[inst.uid].quantity_lots, 500)

    def test_engine_run_loop_respects_max_iterations(self) -> None:
        broker = PaperBroker(PaperBrokerConfig(initial_cash=Decimal("10000")))
        strategy = FixedTargetStrategy(target=Decimal("0.2"))
        engine = TradingEngine(
            strategy=strategy,
            broker=broker,
            risk_manager=RiskManager(RiskConfig(enforce_schedule=False)),
            config=EngineConfig(ticker="SBER", poll_interval_seconds=0.001),
        )
        engine.run_loop(max_iterations=2)
        self.assertTrue(strategy.stopped)

    def test_cli_paper_once_smoke(self) -> None:
        exit_code = cli_main(
            ["--mode", "paper", "--strategy", "stub", "--ticker", "SBER", "--once", "--no-schedule-guard"]
        )
        self.assertEqual(exit_code, 0)


if __name__ == "__main__":
    unittest.main()

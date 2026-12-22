"""Tests for domain models, Strategy contract, and StrategyRegistry."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from t_invest_bot.models import (
    AccountState,
    Bar,
    InstrumentInfo,
    OrderBookLevel,
    OrderBookSnapshot,
    StrategyContext,
    TargetWeight,
)
from t_invest_bot.strategy.base import AbstractStubStrategy, Strategy
from t_invest_bot.strategy.registry import StrategyRegistry, load_strategy


class DummyStrategy(Strategy):
    @property
    def name(self) -> str:
        return "dummy"

    @property
    def timeframe(self) -> str:
        return "5m"

    def on_bar(self, bar: Bar, context: StrategyContext) -> TargetWeight | None:
        return TargetWeight(instrument_id=context.instrument.uid, weight=Decimal("0.5"))


class ModelsAndStrategyTests(unittest.TestCase):
    def test_orderbook_spread_and_mid(self) -> None:
        book = OrderBookSnapshot(
            instrument_id="uid-1",
            timestamp=datetime.now(timezone.utc),
            bids=[OrderBookLevel(price=Decimal("99.5"), quantity=10)],
            asks=[OrderBookLevel(price=Decimal("100.5"), quantity=12)],
        )
        self.assertEqual(book.best_bid, Decimal("99.5"))
        self.assertEqual(book.best_ask, Decimal("100.5"))
        self.assertEqual(book.mid_price, Decimal("100.0"))
        self.assertEqual(book.spread_bps, Decimal("100.0"))

    def test_abstract_stub_strategy_is_safe_noop(self) -> None:
        stub = AbstractStubStrategy()
        self.assertEqual(stub.name, "stub")
        self.assertEqual(stub.timeframe, "1h")
        bar = Bar(
            timestamp=datetime.now(timezone.utc),
            open=Decimal("100"),
            high=Decimal("101"),
            low=Decimal("99"),
            close=Decimal("100"),
            volume=10,
        )
        ctx = StrategyContext(
            account=AccountState(account_id="a1", equity=Decimal("1000"), cash=Decimal("1000")),
            instrument=InstrumentInfo(uid="u1", figi="BBG1", ticker="SBER", class_code="TQBR"),
        )
        stub.on_start(ctx)
        self.assertIsNone(stub.on_bar(bar, ctx))
        stub.on_stop()

    def test_registry_register_and_load(self) -> None:
        reg = StrategyRegistry()
        reg.register("dummy", DummyStrategy)
        self.assertEqual(reg.list_strategies(), ["dummy"])
        inst = reg.load("dummy")
        self.assertIsInstance(inst, DummyStrategy)
        self.assertEqual(inst.timeframe, "5m")

    def test_registry_rejects_non_strategy(self) -> None:
        reg = StrategyRegistry()
        with self.assertRaises(TypeError):
            reg.register("bad", dict)  # type: ignore[arg-type]

    def test_load_strategy_by_dotted_path_and_default_name(self) -> None:
        stub = load_strategy("stub")
        self.assertIsInstance(stub, AbstractStubStrategy)

        loaded = load_strategy(
            "t_invest_bot.strategy.base:AbstractStubStrategy",
            name="custom-stub",
            timeframe="15m",
        )
        self.assertEqual(loaded.name, "custom-stub")
        self.assertEqual(loaded.timeframe, "15m")


if __name__ == "__main__":
    unittest.main()

"""Unit tests for the real-time bar-by-bar emulator."""

from __future__ import annotations

import unittest
from decimal import Decimal

from t_invest_bot.emulator import run_emulation
from t_invest_bot.strategy.tsmom_b237 import TsmomB237Strategy
from test_tsmom_b237 import _make_bars


class TestEmulator(unittest.TestCase):
    def test_emulation_replays_downtrend_and_emits_short_fills(self) -> None:
        bars = _make_bars(1700, 50000.0, -0.0006)
        strat = TsmomB237Strategy()
        report = run_emulation(
            bars=bars,
            strategy=strat,
            ticker="BTCUSDperp",
            warmup_bars=1550,
            initial_cash=Decimal("10000000"),
            spread_bps=Decimal("4"),
        )
        self.assertEqual(report.bars_replayed, 150)
        self.assertGreaterEqual(report.orders_filled, 1)
        self.assertLess(report.final_weight, 0.0)
        self.assertGreater(report.ret_pct, 0.0)


if __name__ == "__main__":
    unittest.main()

"""Unit tests for B4_34 (none) strategy."""

from __future__ import annotations

import unittest
from datetime import timedelta, timezone
from decimal import Decimal

from t_invest_bot.emulator import run_emulation
from t_invest_bot.models import Bar
from t_invest_bot.strategy.b4_34_none import B434NoneStrategy
from t_invest_bot.strategy.registry import load_strategy
from t_invest_bot.time_utils import to_exchange_time
from test_tsmom_b237 import _make_bars


class TestB434None(unittest.TestCase):
    def test_timezone_sync_utc_vs_plus5(self) -> None:
        bars_utc = _make_bars(1900, 50000.0, -0.0006)
        tz_plus5 = timezone(timedelta(hours=5))
        bars_p5 = [
            Bar(
                timestamp=b.timestamp.astimezone(tz_plus5),
                open=b.open,
                high=b.high,
                low=b.low,
                close=b.close,
                volume=b.volume,
                is_complete=b.is_complete,
            )
            for b in bars_utc
        ]
        self.assertEqual(to_exchange_time(bars_utc[-1].timestamp), to_exchange_time(bars_p5[-1].timestamp))
        rep_utc = run_emulation(bars_utc, B434NoneStrategy(leverage=2.5), warmup_bars=1800, max_leverage=Decimal("4.0"))
        rep_p5 = run_emulation(bars_p5, B434NoneStrategy(leverage=2.5), warmup_bars=1800, max_leverage=Decimal("4.0"))
        self.assertEqual(rep_utc.final_weight, rep_p5.final_weight)
        self.assertEqual(rep_utc.ret_pct, rep_p5.ret_pct)

    def test_registry_and_emulation_with_leverage(self) -> None:
        strat = load_strategy("b4_34_none", leverage=2.5)
        self.assertIsInstance(strat, B434NoneStrategy)
        bars = _make_bars(1900, 50000.0, -0.0006)
        report = run_emulation(
            bars=bars,
            strategy=strat,
            ticker="BTCUSDperp",
            warmup_bars=1780,
            initial_cash=Decimal("10000000"),
            spread_bps=Decimal("4"),
            max_leverage=Decimal("4.0"),
        )
        self.assertEqual(report.bars_replayed, 120)
        self.assertGreaterEqual(report.orders_filled, 1)
        self.assertLess(report.final_weight, 0.0)
        self.assertGreater(report.ret_pct, 0.0)


if __name__ == "__main__":
    unittest.main()

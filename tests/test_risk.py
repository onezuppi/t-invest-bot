"""Tests for RiskManager guardrails."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from t_invest_bot.models import AccountState, TargetWeight
from t_invest_bot.risk import RiskConfig, RiskManager


class RiskManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        # 2026-12-16 12:00 UTC == 15:00 MSK (Wednesday)
        self.trading_now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
        # 2026-12-19 12:00 UTC == Saturday
        self.weekend_now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
        # 2026-12-16 05:00 UTC == 08:00 MSK (before 10:00 MSK)
        self.early_now = datetime(2026, 12, 16, 5, 0, tzinfo=timezone.utc)

        self.account = AccountState(
            account_id="acc-1",
            equity=Decimal("100000"),
            cash=Decimal("100000"),
            daily_pnl=Decimal("0"),
        )

    def test_leverage_cap_clamps_long_and_short(self) -> None:
        rm = RiskManager(RiskConfig(max_leverage=Decimal("1.5"), min_delta_weight=Decimal("0.01")))
        long_sig = TargetWeight(instrument_id="u1", weight=Decimal("2.5"))
        dec_long = rm.evaluate(long_sig, self.account, Decimal("0"), now=self.trading_now)
        self.assertTrue(dec_long.approved)
        self.assertEqual(dec_long.target_weight, Decimal("1.5"))

        short_sig = TargetWeight(instrument_id="u1", weight=Decimal("-3.0"))
        dec_short = rm.evaluate(short_sig, self.account, Decimal("0"), now=self.trading_now)
        self.assertTrue(dec_short.approved)
        self.assertEqual(dec_short.target_weight, Decimal("-1.5"))

    def test_deadband_blocks_micro_rebalance(self) -> None:
        rm = RiskManager(RiskConfig(min_delta_weight=Decimal("0.05")))
        sig = TargetWeight(instrument_id="u1", weight=Decimal("0.53"))
        dec = rm.evaluate(sig, self.account, Decimal("0.50"), now=self.trading_now)
        self.assertFalse(dec.approved)
        self.assertEqual(dec.target_weight, Decimal("0.50"))
        self.assertIn("min_delta_weight", dec.reason.lower())

    def test_schedule_guard_blocks_off_hours_and_weekends(self) -> None:
        rm = RiskManager(RiskConfig(enforce_schedule=True))
        sig = TargetWeight(instrument_id="u1", weight=Decimal("0.5"))

        dec_early = rm.evaluate(sig, self.account, Decimal("0"), now=self.early_now)
        self.assertFalse(dec_early.approved)

        dec_weekend = rm.evaluate(sig, self.account, Decimal("0"), now=self.weekend_now)
        self.assertFalse(dec_weekend.approved)

    def test_daily_loss_kill_switch_latches(self) -> None:
        rm = RiskManager(RiskConfig(max_daily_loss_pct=Decimal("0.03")))
        losing_account = AccountState(
            account_id="acc-1",
            equity=Decimal("100000"),
            cash=Decimal("100000"),
            daily_pnl=Decimal("-3500"),
        )
        sig = TargetWeight(instrument_id="u1", weight=Decimal("0.8"))
        dec = rm.evaluate(sig, losing_account, Decimal("0.5"), now=self.trading_now)
        self.assertFalse(dec.approved)
        self.assertTrue(dec.kill_switch_triggered)
        self.assertEqual(dec.target_weight, Decimal("0"))
        self.assertTrue(rm.kill_switch_active)

        # Remains latched even if PnL recovers until reset_kill_switch() is called
        dec2 = rm.evaluate(sig, self.account, Decimal("0"), now=self.trading_now)
        self.assertTrue(dec2.kill_switch_triggered)
        rm.reset_kill_switch()
        dec3 = rm.evaluate(sig, self.account, Decimal("0"), now=self.trading_now)
        self.assertTrue(dec3.approved)


if __name__ == "__main__":
    unittest.main()

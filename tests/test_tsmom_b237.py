"""Unit tests for B2_37 TSMOM strategy."""

from __future__ import annotations

import math
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from t_invest_bot.models import AccountState, Bar, InstrumentInfo, OrderBookSnapshot, StrategyContext
from t_invest_bot.strategy.registry import load_strategy
from t_invest_bot.strategy.tsmom_b237 import TsmomB237Config, TsmomB237Strategy


def _make_bars(hours: int, start_price: float, hourly_growth: float, alternate: bool = False) -> list[Bar]:
    # End at 13:00 UTC == 16:00 MSK
    end_dt = datetime(2026, 12, 18, 13, 0, tzinfo=timezone.utc)
    start_dt = end_dt - timedelta(hours=hours - 1)
    bars: list[Bar] = []
    px = start_price
    for i in range(hours):
        if alternate:
            px = start_price * (1.02 if i % 2 == 0 else 0.9804)
        else:
            px = px * (1.0 + hourly_growth)
        d = Decimal(f"{px:.2f}")
        bars.append(
            Bar(
                timestamp=start_dt + timedelta(hours=i),
                open=d,
                high=d,
                low=d,
                close=d,
                volume=100,
                is_complete=True,
            )
        )
    return bars


def _make_context(bars: list[Bar]) -> StrategyContext:
    inst = InstrumentInfo(uid="u1", figi="f1", ticker="BTCUSDperp", class_code="SPBFUT")
    return StrategyContext(
        account=AccountState(account_id="acc1", equity=Decimal("100000"), cash=Decimal("100000")),
        instrument=inst,
        orderbook=OrderBookSnapshot(instrument_id="u1", timestamp=bars[-1].timestamp),
        history=bars,
    )


class TestTsmomB237(unittest.TestCase):
    def test_registry_load(self) -> None:
        strat = load_strategy("tsmom_b237")
        self.assertIsInstance(strat, TsmomB237Strategy)
        self.assertEqual(strat.timeframe, "1h")
        self.assertGreater(strat.required_bars, 1488)

    def test_ignores_non_rebalance_hour(self) -> None:
        bars = _make_bars(1600, 100.0, 0.0005)
        # Shift by +1h so latest bar is 14:00 UTC (17:00 MSK != 16:00 MSK)
        shifted = [
            Bar(
                timestamp=b.timestamp + timedelta(hours=1),
                open=b.open,
                high=b.high,
                low=b.low,
                close=b.close,
                volume=b.volume,
                is_complete=True,
            )
            for b in bars
        ]
        strat = TsmomB237Strategy()
        self.assertIsNone(strat.on_bar(shifted[-1], _make_context(shifted)))

    def test_uptrend_long_and_downtrend_short(self) -> None:
        up_bars = _make_bars(1600, 100.0, 0.0006)
        strat_up = TsmomB237Strategy()
        sig_up = strat_up.on_bar(up_bars[-1], _make_context(up_bars))
        self.assertIsNotNone(sig_up)
        self.assertGreater(sig_up.weight, Decimal("0"))
        self.assertLessEqual(sig_up.weight, Decimal("1.0"))

        down_bars = _make_bars(1600, 100.0, -0.0006)
        strat_down = TsmomB237Strategy()
        sig_down = strat_down.on_bar(down_bars[-1], _make_context(down_bars))
        self.assertIsNotNone(sig_down)
        self.assertLess(sig_down.weight, Decimal("0"))
        self.assertGreaterEqual(sig_down.weight, Decimal("-1.0"))

    def test_choppy_market_stays_flat(self) -> None:
        chop_bars = _make_bars(1600, 100.0, 0.0, alternate=True)
        strat = TsmomB237Strategy()
        sig = strat.on_bar(chop_bars[-1], _make_context(chop_bars))
        self.assertIsNotNone(sig)
        self.assertEqual(sig.weight, Decimal("0.0000"))

    def test_rebalance_buffer_blocks_small_change(self) -> None:
        bars = _make_bars(1600, 100.0, 0.0006)
        strat = TsmomB237Strategy(TsmomB237Config(buf=0.25))
        sig1 = strat.on_bar(bars[-1], _make_context(bars))
        self.assertIsNotNone(sig1)
        first_w = sig1.weight

        # Next day at 16:00 MSK with nearly identical slope -> weight should stay unchanged due to buf=0.25
        next_bars = _make_bars(1600, 100.0, 0.00061)
        shifted_next = [
            Bar(
                timestamp=b.timestamp + timedelta(days=1),
                open=b.open,
                high=b.high,
                low=b.low,
                close=b.close,
                volume=b.volume,
                is_complete=True,
            )
            for b in next_bars
        ]
        sig2 = strat.on_bar(shifted_next[-1], _make_context(shifted_next))
        self.assertIsNotNone(sig2)
        self.assertEqual(sig2.weight, first_w)


if __name__ == "__main__":
    unittest.main()

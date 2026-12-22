"""Tests for PaperBroker simulation."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from t_invest_bot.broker.paper import PaperBroker, PaperBrokerConfig
from t_invest_bot.models import Bar, OrderRequest, OrderSide, OrderStatus, OrderType


class PaperBrokerTests(unittest.TestCase):
    def test_market_buy_sell_with_spread_slippage_and_carry(self) -> None:
        broker = PaperBroker(
            PaperBrokerConfig(
                initial_cash=Decimal("100000"),
                spread_bps=Decimal("10"),
                slippage_bps=Decimal("5"),
                overnight_carry_bps=Decimal("10"),
                default_price=Decimal("100"),
            )
        )
        inst = broker.get_instrument("SBER", "TQBR")
        now = datetime.now(timezone.utc)
        broker.seed_bars(
            inst.uid,
            [
                Bar(
                    timestamp=now,
                    open=Decimal("100"),
                    high=Decimal("101"),
                    low=Decimal("99"),
                    close=Decimal("100"),
                    volume=500,
                )
            ],
        )

        buy_res = broker.place_order(
            OrderRequest(
                instrument_id=inst.uid,
                side=OrderSide.BUY,
                quantity_lots=100,
                order_type=OrderType.MARKET,
            )
        )
        self.assertEqual(buy_res.status, OrderStatus.FILLED)
        self.assertEqual(buy_res.executed_lots, 100)
        # Best ask = 100 * (1 + 0.0005) = 100.05; slippage +0.0005 -> > 100.05
        self.assertGreater(buy_res.executed_price, Decimal("100"))

        carry_cost = broker.apply_overnight_carry(days=1)
        self.assertEqual(carry_cost, Decimal("10"))

        state = broker.get_account_state()
        self.assertIn(inst.uid, state.positions)
        self.assertEqual(state.positions[inst.uid].quantity_lots, 100)

        sell_res = broker.place_order(
            OrderRequest(
                instrument_id=inst.uid,
                side=OrderSide.SELL,
                quantity_lots=100,
                order_type=OrderType.MARKET,
            )
        )
        self.assertEqual(sell_res.status, OrderStatus.FILLED)
        final_state = broker.get_account_state()
        self.assertNotIn(inst.uid, final_state.positions)
        self.assertLess(final_state.equity, Decimal("100000"))

    def test_limit_order_rests_and_cancels(self) -> None:
        broker = PaperBroker(PaperBrokerConfig(default_price=Decimal("100")))
        inst = broker.get_instrument("SBER", "TQBR")
        res = broker.place_order(
            OrderRequest(
                instrument_id=inst.uid,
                side=OrderSide.BUY,
                quantity_lots=10,
                order_type=OrderType.LIMIT,
                limit_price=Decimal("90"),
            )
        )
        self.assertEqual(res.status, OrderStatus.NEW)
        self.assertEqual(res.executed_lots, 0)
        self.assertEqual(broker.cancel_all_orders(inst.uid), 1)
        self.assertEqual(broker.cancel_all_orders(inst.uid), 0)


if __name__ == "__main__":
    unittest.main()

"""Regression tests for Round 4 Batch A/B/C fixes."""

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

from t_invest_bot.broker.paper import PaperBroker, PaperBrokerConfig
from t_invest_bot.broker.paper_ledger import PaperLedger
from t_invest_bot.broker.tinvest.orders import submit_order
from t_invest_bot.emulator.data import load_bars_from_csv, validate_bars
from t_invest_bot.models import Bar, InstrumentInfo, OrderRequest, OrderSide, OrderStatus, OrderType


class _Dir(Enum):
    ORDER_DIRECTION_BUY = 1
    ORDER_DIRECTION_SELL = 2


class _OType(Enum):
    ORDER_TYPE_LIMIT = 1
    ORDER_TYPE_MARKET = 2


class _Q:
    def __init__(self, units: int, nano: int) -> None:
        self.units, self.nano = units, nano


class BatchCFixesTests(unittest.TestCase):
    def test_limit_price_rounding_conservative_for_buy_and_sell(self) -> None:
        sdk = SimpleNamespace(OrderDirection=_Dir, OrderType=_OType, Quotation=_Q)
        client = MagicMock()
        client.market_data.get_trading_status.return_value = SimpleNamespace(
            api_trade_available_flag=True, limit_order_available_flag=True, only_best_price=False, trading_status="NORMAL"
        )
        client.orders.get_max_lots.return_value = SimpleNamespace(
            buy_limits=SimpleNamespace(buy_max_lots=10), sell_limits=SimpleNamespace(sell_max_lots=10)
        )
        client.orders.post_order.return_value = SimpleNamespace(
            order_id="o1", execution_report_status="NEW", lots_executed=0, executed_order_price=None, message=""
        )
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR", min_price_increment=Decimal("0.1"))
        submit_order(client, sdk, "acc", OrderRequest("u1", OrderSide.BUY, 1, OrderType.LIMIT, Decimal("100.19")), inst, True, False)
        self.assertEqual(client.orders.post_order.call_args.kwargs["price"].nano, 100_000_000)
        submit_order(client, sdk, "acc", OrderRequest("u1", OrderSide.SELL, 1, OrderType.LIMIT, Decimal("100.11")), inst, True, False)
        self.assertEqual(client.orders.post_order.call_args.kwargs["price"].nano, 200_000_000)

    def test_paper_active_idempotency_class_code_and_slippage(self) -> None:
        broker = PaperBroker(PaperBrokerConfig(initial_cash=Decimal("10000"), spread_bps=Decimal("0"), slippage_bps=Decimal("100")))
        sber_tqbr = InstrumentInfo(uid="u-tqbr", figi="f1", ticker="SBER", class_code="TQBR")
        broker.register_instrument(sber_tqbr)
        other = broker.get_instrument("SBER", "SPBX")
        self.assertNotEqual(other.uid, sber_tqbr.uid)
        self.assertEqual(other.class_code, "SPBX")

        t0 = datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc)
        broker.seed_bars("u-tqbr", [Bar(t0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 1)])
        req = OrderRequest("u-tqbr", OrderSide.BUY, 1, OrderType.LIMIT, Decimal("100"), client_order_id="11111111-1111-4111-8111-111111111111")
        r1 = broker.place_order(req)
        r2 = broker.place_order(req)
        self.assertEqual(r1.status, OrderStatus.NEW)
        self.assertEqual(r2.status, OrderStatus.NEW)
        self.assertEqual(len(broker.get_open_orders("u-tqbr")), 1)
        # Bar close 99.5 -> +1% slippage = 100.495 > limit 100 -> must NOT fill
        broker.push_bar("u-tqbr", Bar(t0 + timedelta(hours=1), Decimal("99.5"), Decimal("99.5"), Decimal("99.5"), Decimal("99.5"), 1))
        self.assertEqual(len(broker.get_open_orders("u-tqbr")), 1)

    def test_paper_ledger_resets_start_of_day_equity_on_new_msk_day(self) -> None:
        ledger = PaperLedger("acc", Decimal("1000"), "RUB")
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR", lot=1)
        ledger.apply_fill(inst, OrderSide.BUY, 1, Decimal("100"))
        s1 = ledger.account_state(lambda _: Decimal("120"), lambda _: 1, now=datetime(2026, 1, 10, 20, 0, tzinfo=timezone.utc))
        self.assertEqual(s1.daily_pnl, Decimal("20"))
        # 21:05 UTC is 00:05 MSK next day -> start_of_day_equity resets to 1020
        s2 = ledger.account_state(lambda _: Decimal("120"), lambda _: 1, now=datetime(2026, 1, 10, 21, 5, tzinfo=timezone.utc))
        self.assertEqual(s2.daily_pnl, Decimal("0"))

    def test_emulator_rejects_duplicate_timestamps_and_bad_ohlc(self) -> None:
        t0 = datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dup.csv"
            p.write_text("timestamp,open,high,low,close,volume\n2026-01-10T10:00:00Z,10,11,9,10,1\n2026-01-10T10:00:00Z,10,11,9,10,1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_bars_from_csv(p)
        with self.assertRaises(ValueError):
            validate_bars([Bar(t0, Decimal("10"), Decimal("9"), Decimal("8"), Decimal("10"), 1)])


if __name__ == "__main__":
    unittest.main()

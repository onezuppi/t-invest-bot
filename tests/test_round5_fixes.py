"""Regression tests for Round 5 review findings."""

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
from t_invest_bot.broker.paper import PaperBroker, PaperBrokerConfig
from t_invest_bot.broker.tinvest.orders import submit_order
from t_invest_bot.cli_args import build_parser, validate_args
from t_invest_bot.emulator.data import validate_bars
from t_invest_bot.engine_state import EngineStateStore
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


class Round5FixesTests(unittest.TestCase):
    def test_live_futures_requires_confirm_margin_and_checks_flags(self) -> None:
        sdk = SimpleNamespace(OrderDirection=_Dir, OrderType=_OType, Quotation=_Q)
        client = MagicMock()
        client.market_data.get_trading_status.return_value = SimpleNamespace(
            api_trade_available_flag=True, market_order_available_flag=True, trading_status="NORMAL"
        )
        client.orders.get_max_lots.return_value = SimpleNamespace(
            sell_margin_limits=SimpleNamespace(sell_max_market_lots=10, sell_max_lots=10)
        )
        client.orders.post_order.return_value = SimpleNamespace(
            order_id="o1", execution_report_status="FILL", lots_executed=1, executed_order_price=None, message=""
        )
        fut = InstrumentInfo(uid="u-fut", figi="f1", ticker="BTCUSDperp", class_code="SPBFUT", instrument_type="futures")
        with self.assertRaises(BrokerError):
            submit_order(client, sdk, "acc", OrderRequest("u-fut", OrderSide.BUY, 1, OrderType.MARKET), fut, False, False)
        res = submit_order(client, sdk, "acc", OrderRequest("u-fut", OrderSide.SELL, 1, OrderType.MARKET), fut, False, True)
        self.assertEqual(res.status, OrderStatus.FILLED)

    def test_lot_notional_rejects_missing_futures_margin_and_bonds(self) -> None:
        with self.assertRaises(ValueError):
            InstrumentInfo(uid="u", figi="f", ticker="F", class_code="SPBFUT", instrument_type="futures").lot_notional(Decimal("100"))
        with self.assertRaises(ValueError):
            InstrumentInfo(uid="b", figi="f", ticker="OFZ", class_code="TQOB", instrument_type="bond").lot_notional(Decimal("100"))

    def test_validate_bars_rejects_partial_bar(self) -> None:
        t0 = datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc)
        with self.assertRaises(ValueError):
            validate_bars([Bar(t0, Decimal("10"), Decimal("11"), Decimal("9"), Decimal("10"), 1, is_complete=False)])

    def test_state_store_isolates_class_codes_and_cli_rejects_nan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s1 = EngineStateStore(tmp, "strat", "SBER", class_code="TQBR")
            s2 = EngineStateStore(tmp, "strat", "SBER", class_code="SPBX")
            self.assertNotEqual(s1._state_file, s2._state_file)
        parser = build_parser()
        args = parser.parse_args(["--leverage", "nan"])
        with self.assertRaises(SystemExit):
            validate_args(parser, args)

    def test_paper_matches_ohlc_range_and_guards_spbfut(self) -> None:
        with self.assertRaises(BrokerError):
            PaperBroker().get_instrument("BTCUSDperp", "SPBFUT")
        broker = PaperBroker(PaperBrokerConfig(spread_bps=Decimal("0"), slippage_bps=Decimal("0")))
        inst = broker.get_instrument("SBER", "TQBR")
        t0 = datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc)
        broker.seed_bars(inst.uid, [Bar(t0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 1)])
        broker.place_order(OrderRequest(inst.uid, OrderSide.BUY, 1, OrderType.LIMIT, Decimal("96")))
        # Low=95 <= 96 even though close=99 -> fills on bar range
        broker.push_bar(inst.uid, Bar(t0 + timedelta(hours=1), Decimal("99"), Decimal("101"), Decimal("95"), Decimal("99"), 1))
        self.assertEqual(len(broker.get_open_orders(inst.uid)), 0)


if __name__ == "__main__":
    unittest.main()

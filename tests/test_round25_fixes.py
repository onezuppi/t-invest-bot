from __future__ import annotations

import unittest
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

from t_tech.invest.schemas import GetMaxLotsRequest, Quotation

from t_invest_bot.broker.base import PreSubmitBrokerError
from t_invest_bot.broker.tinvest.limits import fetch_max_order_lots
from t_invest_bot.emulator.runner import run_emulation
from t_invest_bot.models import Bar, InstrumentInfo, OrderSide, OrderType, TargetWeight
from t_invest_bot.schedule import is_exchange_open
from t_invest_bot.strategy.base import Strategy


class _HoldStrat(Strategy):
    name, timeframe = "hold25", "1h"
    def __init__(self, w: str) -> None:
        self.w = Decimal(w)
    def on_bar(self, bar: Bar, context: object) -> TargetWeight:
        return TargetWeight(context.instrument.uid, self.w, "hold")


class Round25FixesTests(unittest.TestCase):
    def test_max_order_lots_passes_limit_price_and_rejects_oversized_single_lot(self) -> None:
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR", lot=1, min_price_increment=Decimal("0.1"))
        client = MagicMock()
        client.orders.get_max_lots.return_value = SimpleNamespace(buy_limits=SimpleNamespace(buy_max_lots=5, buy_max_market_lots=5))
        sdk = SimpleNamespace(GetMaxLotsRequest=GetMaxLotsRequest, Quotation=Quotation)
        res = fetch_max_order_lots(client, sdk, "a1", inst, Decimal("100.19"), OrderSide.BUY, OrderType.LIMIT, False)
        self.assertEqual(res, 5)
        self.assertEqual(client.orders.get_max_lots.call_args.args[0].price.nano, 100_000_000)
        with self.assertRaises(PreSubmitBrokerError):
            fetch_max_order_lots(client, sdk, "a1", inst, Decimal("100"), OrderSide.BUY, OrderType.MARKET, False, notional_cap_rub=Decimal("50"))

    def test_moex_2026_03_09_open_and_emulator_intrabar_dd_long_short(self) -> None:
        self.assertTrue(is_exchange_open(datetime(2026, 3, 9, 10, 0), "moex_forts", None, time(23, 50), (0, 1, 2, 3, 4), frozenset()))
        t0 = datetime(2026, 1, 10, 0, 0, tzinfo=timezone.utc)
        bars_l = [Bar(t0 + timedelta(hours=i), Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 10, True) for i in range(4)]
        bars_l[2] = Bar(t0 + timedelta(hours=2), Decimal("100"), Decimal("100"), Decimal("50"), Decimal("100"), 10, True)
        rep_l = run_emulation(bars_l, _HoldStrat("1.0"), warmup_bars=1, spread_bps=Decimal("0"))
        self.assertLess(rep_l.max_intrabar_dd_pct, -40.0)
        bars_s = [Bar(t0 + timedelta(hours=i), Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 10, True) for i in range(4)]
        bars_s[2] = Bar(t0 + timedelta(hours=2), Decimal("100"), Decimal("150"), Decimal("100"), Decimal("100"), 10, True)
        rep_s = run_emulation(bars_s, _HoldStrat("-1.0"), warmup_bars=1, spread_bps=Decimal("0"))
        self.assertLess(rep_s.max_intrabar_dd_pct, -40.0)

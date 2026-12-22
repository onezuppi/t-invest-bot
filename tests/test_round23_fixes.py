from __future__ import annotations

import unittest
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

from t_tech.invest.schemas import TimeInterval, TradingInterval

from t_invest_bot.broker.tinvest.market_data import fetch_trading_schedule_open
from t_invest_bot.schedule import is_exchange_open


class Round23FixesTests(unittest.TestCase):
    def test_real_sdk_trading_interval_and_moex_2026_weekend_dsvd(self) -> None:
        now = datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc)  # 12:00 MSK Saturday
        iv = TradingInterval(interval=TimeInterval(start_ts=now - timedelta(hours=1), end_ts=now + timedelta(hours=1)))
        client = MagicMock()
        client.instruments.trading_schedules.return_value = SimpleNamespace(
            exchanges=[SimpleNamespace(days=[SimpleNamespace(date=now, is_trading_day=True, intervals=[iv], start_time=None, end_time=None)])]
        )
        self.assertTrue(fetch_trading_schedule_open(client, "MOEX", now, {}))
        self.assertFalse(fetch_trading_schedule_open(client, "MOEX", now + timedelta(hours=2), {}))
        self.assertTrue(is_exchange_open(datetime(2026, 12, 19, 12, 0), "moex_forts", None, time(23, 50), (0, 1, 2, 3, 4), frozenset()))
        self.assertFalse(is_exchange_open(datetime(2026, 12, 19, 19, 30), "moex_forts", None, time(23, 50), (0, 1, 2, 3, 4), frozenset()))

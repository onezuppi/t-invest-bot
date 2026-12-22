from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, time
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

from t_invest_bot.broker.base import PreSubmitBrokerError
from t_invest_bot.broker.tinvest.orders import assert_tradable
from t_invest_bot.cli import main
from t_invest_bot.engine_state import EngineStateStore
from t_invest_bot.models import InstrumentInfo, OrderRequest, OrderSide, OrderType
from t_invest_bot.schedule import is_exchange_open


class Round20FixesTests(unittest.TestCase):
    def test_cli_init_and_reset_respect_state_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            holder = EngineStateStore(tmp, "stub", "SBER", class_code="TQBR")
            holder.acquire_lock()
            try:
                with self.assertRaises(RuntimeError):
                    main(["--mode", "paper", "--strategy", "stub", "--ticker", "SBER", "--class-code", "TQBR", "--state-dir", tmp, "--init-state"])
                with self.assertRaises(RuntimeError):
                    main(["--mode", "paper", "--strategy", "stub", "--ticker", "SBER", "--class-code", "TQBR", "--state-dir", tmp, "--reset-kill-switch"])
            finally:
                holder.release_lock()

    def test_only_best_price_and_moex_dsvd_end_time(self) -> None:
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR")
        client = MagicMock()
        client.market_data.get_trading_status.return_value = SimpleNamespace(
            api_trade_available_flag=True, limit_order_available_flag=True, market_order_available_flag=True, only_best_price=True, trading_status="SESSION_OPEN"
        )
        with self.assertRaises(PreSubmitBrokerError):
            assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.LIMIT, Decimal("10")), inst, sandbox=False)
        self.assertTrue(is_exchange_open(datetime(2027, 2, 23, 19, 30), "moex_forts", None, time(23, 50), (0, 1, 2, 3, 4), frozenset()))
        self.assertTrue(is_exchange_open(datetime(2027, 2, 20, 18, 30), "moex_forts", None, time(23, 50), (0, 1, 2, 3, 4), frozenset()))
        self.assertFalse(is_exchange_open(datetime(2027, 2, 20, 19, 30), "moex_forts", None, time(23, 50), (0, 1, 2, 3, 4), frozenset()))

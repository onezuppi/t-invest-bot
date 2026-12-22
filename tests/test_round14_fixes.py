"""Regression tests for Round 14 findings."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import t_tech.invest as real_sdk
from t_invest_bot.broker.base import PreSubmitBrokerError
from t_invest_bot.broker.tinvest.convert import map_execution_status
from t_invest_bot.broker.tinvest.instruments import resolve_instrument
from t_invest_bot.broker.tinvest.orders import submit_order
from t_invest_bot.broker.tinvest.sdk import _deadline_for_method
from t_invest_bot.cli_args import build_parser, validate_args
from t_invest_bot.engine_state import EngineStateStore, reconcile_pending_order
from t_invest_bot.models import InstrumentInfo, OrderRequest, OrderResult, OrderSide, OrderStatus, OrderType
from t_invest_bot.risk import RiskConfig, RiskManager
from t_invest_bot.strategy.base import AbstractStubStrategy


class Round14FixesTests(unittest.TestCase):
    def test_deadlines_unknown_status_figi_with_class_code_and_zero_px(self) -> None:
        self.assertEqual(_deadline_for_method("/OrdersService/PostOrder"), 5.0)
        self.assertEqual(_deadline_for_method("/OrdersService/GetOrderState"), 3.0)
        self.assertEqual(_deadline_for_method("/MarketDataService/GetCandles"), 5.0)
        self.assertEqual(_deadline_for_method("/MarketDataService/GetOrderBook"), 3.0)
        self.assertEqual(_deadline_for_method("/InstrumentsService/GetFuturesMargin"), 5.0)
        self.assertEqual(map_execution_status("EXECUTION_REPORT_STATUS_UNSPECIFIED"), OrderStatus.UNKNOWN)

        client = MagicMock()
        client.instruments.get_instrument_by.return_value = SimpleNamespace(
            instrument=SimpleNamespace(uid="u1", figi="BBG004730N88", ticker="SBER", class_code="TQBR", lot=10, instrument_type="share")
        )
        info = resolve_instrument(client, real_sdk, "BBG004730N88", "TQBR")
        self.assertEqual(info.uid, "u1")

        client.market_data.get_trading_status.return_value = SimpleNamespace(api_trade_available_flag=True, limit_order_available_flag=True, trading_status="NORMAL")
        with self.assertRaises(PreSubmitBrokerError):
            submit_order(client, real_sdk, "a", OrderRequest("u1", OrderSide.BUY, 1, OrderType.LIMIT, Decimal("0.04")), InstrumentInfo("u1", "f1", "SBER", "TQBR", min_price_increment=Decimal("0.1")), False, False)

    def test_fail_closed_requires_state_dir_and_partial_terminal_no_circuit_breaker(self) -> None:
        with self.assertRaises(RuntimeError):
            EngineStateStore(None, "s", "SBER", fail_closed=True)
        with tempfile.TemporaryDirectory() as tmp:
            st = EngineStateStore(tmp, "s", "SBER", fail_closed=True, class_code="TQBR")
            st.pending_order_id = "o1"
            st.pending_client_order_id = "11111111-1111-4111-8111-111111111111"
            broker = MagicMock()
            broker.get_order_state.side_effect = [None, OrderResult("o1", "u1", OrderSide.BUY, 5, 2, Decimal("10"), OrderStatus.CANCELLED, "partial")]
            outcome, _ = reconcile_pending_order(broker, st, SimpleNamespace(get_state=lambda: {}), RiskManager(), None, "a")
            self.assertEqual(outcome, "PARTIAL_TERMINAL")
            self.assertFalse(st.reject_circuit_breaker)

    def test_cli_env_choices_2026_holiday_and_strategy_fingerprint(self) -> None:
        with patch.dict(os.environ, {"TINVEST_MODE": "invalid_mode"}, clear=False):
            p = build_parser()
            with self.assertRaises(SystemExit):
                validate_args(p, p.parse_args([]))
        rm = RiskManager(RiskConfig(enforce_schedule=True, schedule_profile="spb_crypto"))
        self.assertFalse(rm.is_within_schedule(datetime(2026, 2, 23, 5, 0, tzinfo=timezone.utc)))  # 08:00 MSK holiday
        self.assertTrue(rm.is_within_schedule(datetime(2026, 2, 23, 7, 0, tzinfo=timezone.utc)))   # 10:00 MSK holiday
        self.assertEqual(AbstractStubStrategy().config_fingerprint(), AbstractStubStrategy().config_fingerprint())


if __name__ == "__main__":
    unittest.main()

"""Regression tests for Round 7 findings using real t_tech.invest SDK schemas."""

from __future__ import annotations

import sys
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import t_tech.invest as real_sdk
from t_invest_bot.broker.base import BrokerError
from t_invest_bot.broker.tinvest import TInvestBroker
from t_invest_bot.broker.tinvest.orders import assert_tradable
from t_invest_bot.emulator.cli import main as emulator_main
from t_invest_bot.engine_state import EngineStateStore
from t_invest_bot.execution import liquidate_all_positions
from t_invest_bot.models import AccountState, InstrumentInfo, OrderRequest, OrderResult, OrderSide, OrderStatus, OrderType, Position
from t_invest_bot.risk import RiskConfig, RiskManager


class Round7FixesTests(unittest.TestCase):
    def test_real_sdk_trading_status_order_id_type_and_direction(self) -> None:
        client = MagicMock()
        client.users.get_accounts.return_value = SimpleNamespace(accounts=[SimpleNamespace(id="acc-1")])
        client.market_data.get_trading_status.return_value = real_sdk.GetTradingStatusResponse(
            figi="BBG1",
            trading_status=real_sdk.SecurityTradingStatus.SECURITY_TRADING_STATUS_NORMAL_TRADING,
            limit_order_available_flag=True,
            market_order_available_flag=True,
            api_trade_available_flag=True,
        )
        inst_ok = InstrumentInfo(uid="u1", figi="BBG1", ticker="SBER", class_code="TQBR", api_trade_available_flag=True, buy_available_flag=True)
        assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.MARKET), inst_ok, sandbox=False)
        inst_no_buy = InstrumentInfo(uid="u1", figi="BBG1", ticker="SBER", class_code="TQBR", buy_available_flag=False)
        with self.assertRaises(BrokerError):
            assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.MARKET), inst_no_buy, sandbox=False)

        @contextmanager
        def factory():
            yield client

        broker = TInvestBroker(token="t", sandbox=True, client_factory=factory, sdk_module=real_sdk)
        client.orders.get_order_state.return_value = SimpleNamespace(
            order_id="srv-1", instrument_uid="u1", direction=real_sdk.OrderDirection.ORDER_DIRECTION_BUY,
            lots_requested=1, lots_executed=1, executed_order_price=None,
            execution_report_status=real_sdk.OrderExecutionReportStatus.EXECUTION_REPORT_STATUS_FILL, message="",
        )
        st = broker.get_order_state("req-uuid", by_request_id=True)
        self.assertIsNotNone(st)
        self.assertEqual(st.side, OrderSide.BUY)
        self.assertEqual(client.orders.get_order_state.call_args.kwargs["order_id_type"], real_sdk.schemas.OrderIdType.ORDER_ID_TYPE_REQUEST)

    def test_liquidate_stops_immediately_on_reject_and_fail_closed_missing_state(self) -> None:
        broker = MagicMock()
        broker.get_open_orders.return_value = []
        broker.place_order.return_value = OrderResult("o1", "u1", OrderSide.SELL, 1, 0, None, OrderStatus.REJECTED, "denied")
        acct = AccountState("a1", Decimal("1000"), Decimal("1000"), positions={"u1": Position("u1", "SBER", 1)})
        with self.assertRaises(RuntimeError):
            liquidate_all_positions(broker, acct)
        self.assertEqual(broker.place_order.call_count, 1)
        with tempfile.TemporaryDirectory() as tmp:
            store = EngineStateStore(tmp, "s", "SBER", fail_closed=True, class_code="TQBR")
            with self.assertRaises(RuntimeError):
                store.load(MagicMock(), RiskManager(), expected_account_id="a1")

    def test_moex_forts_closed_weekend_and_emulator_rejects_short_warmup(self) -> None:
        rm = RiskManager(RiskConfig(enforce_schedule=True, schedule_profile="moex_forts"))
        self.assertFalse(rm.is_within_schedule(datetime(2026, 12, 31, 7, 0, tzinfo=timezone.utc)))  # Dec 31 closed
        self.assertTrue(rm.is_within_schedule(datetime(2026, 12, 19, 7, 0, tzinfo=timezone.utc)))  # Sat 10:00 MSK DSVD
        with tempfile.TemporaryDirectory() as tmp:
            csv_p = Path(tmp) / "short.csv"
            csv_p.write_text("timestamp,open,high,low,close,volume\n2026-01-10T10:00:00Z,10,11,9,10,1\n2026-01-10T11:00:00Z,10,11,9,10,1\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                emulator_main(["--csv", str(csv_p), "--strategy", "tsmom_b237", "--days", "1"])


if __name__ == "__main__":
    unittest.main()

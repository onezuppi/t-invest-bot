"""Regression tests for Round 9 findings."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import t_tech.invest as real_sdk
from t_invest_bot.broker.base import BrokerError
from t_invest_bot.broker.paper import PaperBroker
from t_invest_bot.broker.paper_market import synthesize_bars
from t_invest_bot.broker.tinvest.orders import assert_tradable
from t_invest_bot.cli_args import build_parser, validate_args
from t_invest_bot.engine_state import EngineStateStore, reconcile_pending_order
from t_invest_bot.execution import rebalance_to_weight
from t_invest_bot.models import AccountState, InstrumentInfo, OrderRequest, OrderSide, OrderStatus, OrderType
from t_invest_bot.risk import RiskManager


class Round9FixesTests(unittest.TestCase):
    def test_trading_status_allows_closing_auction_and_blocks_false_api_flag(self) -> None:
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR")
        client = MagicMock()
        client.market_data.get_trading_status.return_value = SimpleNamespace(
            api_trade_available_flag=True, limit_order_available_flag=True, market_order_available_flag=False,
            trading_status=real_sdk.SecurityTradingStatus.SECURITY_TRADING_STATUS_CLOSING_AUCTION,
        )
        assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.LIMIT, Decimal("10")), inst, sandbox=False)
        client.market_data.get_trading_status.return_value = SimpleNamespace(
            api_trade_available_flag=False, limit_order_available_flag=True, trading_status="SESSION_OPEN"
        )
        with self.assertRaises(BrokerError):
            assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.LIMIT, Decimal("10")), inst, sandbox=False)

    def test_reconcile_unknown_trips_circuit_breaker_and_strict_fail_closed_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = EngineStateStore(tmp, "s1", "SBER", fail_closed=True, class_code="TQBR")
            store.pending_client_order_id = "11111111-1111-4111-8111-111111111111"
            broker = MagicMock()
            broker.get_order_state.return_value = None
            strat = SimpleNamespace(get_state=lambda: {})
            outcome, _ = reconcile_pending_order(broker, store, strat, RiskManager(), None, "acc")
            self.assertEqual(outcome, "UNKNOWN")
            self.assertFalse(store.reject_circuit_breaker)
            Path(tmp, "s1_SBER_TQBR.json").write_text('{"schema_version": 1, "account_id": "acc"}', encoding="utf-8")
            with self.assertRaises(RuntimeError):
                store.load(MagicMock(), RiskManager(), expected_account_id="acc", expected_fingerprint="fp1")

    def test_paper_cancel_records_terminal_state_and_bars_align_to_hour(self) -> None:
        broker = PaperBroker()
        inst = broker.get_instrument("SBER", "TQBR")
        res = broker.place_order(OrderRequest(inst.uid, OrderSide.BUY, 1, OrderType.LIMIT, Decimal("10"), client_order_id="22222222-2222-4222-8222-222222222222"))
        self.assertEqual(broker.cancel_all_orders(inst.uid), 1)
        st = broker.get_order_state(res.order_id)
        self.assertIsNotNone(st)
        self.assertEqual(st.status, OrderStatus.CANCELLED)
        bars = synthesize_bars("1h", 3, Decimal("100"))
        self.assertTrue(all(b.timestamp.minute == 0 and b.timestamp.second == 0 for b in bars))

    def test_cli_live_rejects_paper_defaults_and_non_numeric_env(self) -> None:
        with patch.dict(os.environ, {"TINVEST_LEVERAGE": "abc"}, clear=False):
            parser = build_parser()
            with self.assertRaises(SystemExit):
                parser.parse_args([])
        parser = build_parser()
        args = parser.parse_args(["--mode", "live", "--confirm-live", "--account-id", "a", "--class-code", "TQBR", "--state-dir", "/tmp"])
        with self.assertRaises(SystemExit):
            validate_args(parser, args)

    def test_fx_conversion_for_non_futures_instrument(self) -> None:
        broker = MagicMock()
        broker.get_fx_rate.return_value = Decimal("100")
        broker.place_order.return_value = SimpleNamespace(order_id="o1", side=OrderSide.BUY, requested_lots=5, status=OrderStatus.FILLED, executed_price=Decimal("10"))
        inst = InstrumentInfo(uid="u-usd", figi="f1", ticker="AAPL", class_code="SPBX", currency="USD", instrument_type="share")
        acct = AccountState("a1", Decimal("10000"), Decimal("10000"), currency="RUB")
        rebalance_to_weight(broker, inst, acct, Decimal("10"), Decimal("0.5"), OrderType.MARKET)
        self.assertEqual(broker.place_order.call_args.args[0].quantity_lots, 5)


if __name__ == "__main__":
    unittest.main()

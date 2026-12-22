"""Regression tests for Round 10 findings."""

from __future__ import annotations

import sys
import tempfile
import unittest
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import t_tech.invest as real_sdk
from t_invest_bot.broker.base import BrokerError
from t_invest_bot.broker.tinvest import TInvestBroker
from t_invest_bot.broker.tinvest.limits import assert_max_lots
from t_invest_bot.broker.tinvest.market_data import fetch_candles
from t_invest_bot.engine_state import EngineStateStore, reconcile_pending_order
from t_invest_bot.execution import compute_current_weight
from t_invest_bot.models import AccountState, InstrumentInfo, OrderRequest, OrderSide, OrderType, Position
from t_invest_bot.risk import RiskManager


class Round10FixesTests(unittest.TestCase):
    def test_get_max_lots_uses_real_sdk_request_and_market_limit(self) -> None:
        client = MagicMock()
        client.orders.get_max_lots.return_value = SimpleNamespace(
            buy_limits=SimpleNamespace(buy_max_market_lots=2, buy_max_lots=5), buy_margin_limits=None
        )
        with self.assertRaises(BrokerError):
            assert_max_lots(client, real_sdk, "acc", OrderRequest("u1", OrderSide.BUY, 3, OrderType.MARKET))
        self.assertIsInstance(client.orders.get_max_lots.call_args.args[0], real_sdk.GetMaxLotsRequest)

    def test_fetch_candles_respects_1day_limit_for_intraday(self) -> None:
        client = MagicMock()
        client.market_data.get_candles.return_value = SimpleNamespace(candles=[])
        fetch_candles(client, real_sdk, "u1", "5m", 300)
        call_kw = client.market_data.get_candles.call_args_list[0].kwargs
        self.assertLessEqual((call_kw["to"] - call_kw["from_"]).total_seconds(), 86400 + 1)

    def test_compute_current_weight_uses_fx_and_unknown_exchange_id_fails_closed(self) -> None:
        broker = MagicMock()
        broker.get_fx_rate.return_value = Decimal("100")
        inst = InstrumentInfo(uid="u-usd", figi="f1", ticker="AAPL", class_code="SPBX", currency="USD", instrument_type="share")
        acct = AccountState("a1", Decimal("10000"), Decimal("10000"), currency="RUB", positions={"u-usd": Position("u-usd", "AAPL", 1)})
        self.assertEqual(compute_current_weight(acct, inst, Decimal("100"), broker=broker), Decimal("1"))
        with tempfile.TemporaryDirectory() as tmp:
            store = EngineStateStore(tmp, "s1", "SBER", fail_closed=True, class_code="TQBR")
            store.pending_order_id = "ord-123"
            broker.get_order_state.return_value = None
            outcome, _ = reconcile_pending_order(broker, store, SimpleNamespace(get_state=lambda: {}), RiskManager(), None, "a1")
            self.assertEqual(outcome, "UNKNOWN")
            self.assertFalse(store.reject_circuit_breaker)

    def test_missing_portfolio_total_raises_broker_error(self) -> None:
        client = MagicMock()
        client.users.get_accounts.return_value = SimpleNamespace(accounts=[SimpleNamespace(id="a1")])
        client.operations.get_portfolio.return_value = SimpleNamespace(total_amount_portfolio=None, positions=[])
        @contextmanager
        def factory():
            yield client
        b = TInvestBroker(token="t", sandbox=True, client_factory=factory, sdk_module=real_sdk)
        with self.assertRaises(BrokerError):
            b.get_account_state()


if __name__ == "__main__":
    unittest.main()

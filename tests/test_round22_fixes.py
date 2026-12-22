from __future__ import annotations

import unittest
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

from t_invest_bot.broker.base import BrokerError
from t_invest_bot.broker.tinvest.broker import TInvestBroker
from t_invest_bot.broker.tinvest.limits import fetch_fx_rate
from t_invest_bot.broker.tinvest.market_data import fetch_orderbook
from t_invest_bot.execution import liquidate_all_positions
from t_invest_bot.models import AccountState, InstrumentInfo, OrderResult, OrderSide, OrderStatus, Position, TargetWeight
from t_invest_bot.risk import RiskManager
from t_invest_bot.schedule import is_exchange_open


class Round22FixesTests(unittest.TestCase):
    def test_liquidate_retries_after_cancelled_partial_fill(self) -> None:
        broker = MagicMock()
        a2 = AccountState("a", Decimal("1000"), Decimal("1000"), "RUB", {"u1": Position("u1", "SBER", 2, Decimal("10"), Decimal("10"))})
        a1 = AccountState("a", Decimal("1000"), Decimal("1000"), "RUB", {"u1": Position("u1", "SBER", 1, Decimal("10"), Decimal("10"))})
        a0 = AccountState("a", Decimal("1000"), Decimal("1000"), "RUB", {})
        broker.get_open_orders.return_value = []
        broker.place_order.side_effect = [
            OrderResult("o1", "u1", OrderSide.SELL, 2, 1, Decimal("10"), OrderStatus.CANCELLED),
            OrderResult("o2", "u1", OrderSide.SELL, 1, 1, Decimal("10"), OrderStatus.FILLED),
        ]
        broker.get_account_state.side_effect = [a1, a0]
        res = liquidate_all_positions(broker, a2, poll_interval=0.001)
        self.assertEqual(res.order_id, "o2")
        self.assertEqual(broker.place_order.call_count, 2)

    def test_moex_2026_holiday_dsvd_and_eur_fx_ticker(self) -> None:
        self.assertTrue(is_exchange_open(datetime(2026, 2, 23, 10, 0), "moex_forts", None, time(23, 50), (0, 1, 2, 3, 4), frozenset()))
        client = MagicMock()
        client.instruments.find_instrument.return_value = SimpleNamespace(instruments=[SimpleNamespace(uid="u-eur", ticker="EUR000UTSTOM")])
        client.market_data.get_last_prices.return_value = SimpleNamespace(last_prices=[SimpleNamespace(price=SimpleNamespace(units=100, nano=0))])
        self.assertEqual(fetch_fx_rate(client, "EUR", "RUB"), Decimal("100"))
        client.instruments.find_instrument.assert_called_with(query="EUR000UTSTOM")
        self.assertEqual(fetch_fx_rate(client, "RUB", "EUR"), Decimal("0.01"))

    def test_get_positions_overrides_stale_portfolio_and_orderbook_staleness_and_nan_risk(self) -> None:
        client = MagicMock()
        sdk = SimpleNamespace(InstrumentIdType=SimpleNamespace(INSTRUMENT_ID_TYPE_UID="UID", INSTRUMENT_ID_TYPE_ID="ID", INSTRUMENT_ID_TYPE_TICKER="T"), CandleInterval=SimpleNamespace())
        client.operations.get_portfolio.return_value = SimpleNamespace(
            total_amount_portfolio=SimpleNamespace(units=1000, nano=0, currency="rub"),
            total_amount_currencies=SimpleNamespace(units=1000, nano=0),
            daily_yield=SimpleNamespace(units=0, nano=0),
            positions=[SimpleNamespace(instrument_uid="u1", ticker="SBER", quantity=SimpleNamespace(units=100, nano=0), blocked_lots=None, average_position_price=None, current_price=None, expected_yield=None)],
        )
        client.operations.get_positions.return_value = SimpleNamespace(securities=[SimpleNamespace(instrument_uid="u1", balance=80, blocked=20)], futures=[])
        broker = TInvestBroker(token="t", account_id="a1", sandbox=True, client_factory=lambda: MagicMock(__enter__=lambda s: client, __exit__=lambda s, *a: False), sdk_module=sdk)
        broker._uid_lot_cache["u1"] = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR", lot=10)
        pos_u1 = broker.get_account_state().positions["u1"]
        self.assertEqual((pos_u1.quantity_lots, pos_u1.blocked_lots), (10, 2))
        old_ts = datetime.now(timezone.utc) - timedelta(minutes=20)
        client.market_data.get_order_book.return_value = SimpleNamespace(orderbook_ts=old_ts, bids=[], asks=[], last_price=None)
        with self.assertRaises(BrokerError):
            fetch_orderbook(client, "u1", 5)
        dec = RiskManager().evaluate(TargetWeight("u1", Decimal("NaN"), "nan"), AccountState("a", Decimal("100"), Decimal("100"), "RUB", {}), Decimal("0"))
        self.assertFalse(dec.approved)
        dec_inf = RiskManager().evaluate(TargetWeight("u1", Decimal("0.1"), "ok"), AccountState("a", Decimal("100"), Decimal("100"), "RUB", {}), Decimal("Infinity"))
        self.assertFalse(dec_inf.approved)

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from t_invest_bot.broker.base import PreSubmitBrokerError
from t_invest_bot.broker.tinvest.broker import TInvestBroker
from t_invest_bot.broker.tinvest.limits import fetch_fx_rate
from t_invest_bot.broker.tinvest.orders import assert_tradable
from t_invest_bot.cli_args import build_parser, validate_args
from t_invest_bot.engine_state import EngineStateStore
from t_invest_bot.models import AccountState, InstrumentInfo, OrderRequest, OrderSide, OrderType, TargetWeight
from t_invest_bot.risk import RiskConfig, RiskManager
from t_invest_bot.strategy.registry import load_strategy


class Round18FixesTests(unittest.TestCase):
    def test_ca_cert_exists_and_live_spbfut_requires_margin_confirm(self) -> None:
        pem = Path(__file__).resolve().parents[1] / "certs" / "russian_trusted_root_ca.pem"
        self.assertIn("BEGIN CERTIFICATE", pem.read_text(encoding="utf-8"))
        p = build_parser()
        with tempfile.TemporaryDirectory() as tmp:
            args = p.parse_args(["--mode", "live", "--confirm-live", "--account-id", "a1", "--ticker", "BTCUSDperp", "--class-code", "SPBFUT", "--strategy", "b4_34_none", "--state-dir", tmp])
            with self.assertRaises(SystemExit):
                validate_args(p, args)

    def test_blocked_lots_normalized_from_units_and_trading_schedules_cached(self) -> None:
        client = MagicMock()
        sdk = SimpleNamespace(InstrumentIdType=SimpleNamespace(INSTRUMENT_ID_TYPE_UID="UID", INSTRUMENT_ID_TYPE_ID="ID", INSTRUMENT_ID_TYPE_TICKER="T"), CandleInterval=SimpleNamespace())
        now = datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc)
        client.instruments.get_instrument_by.return_value = SimpleNamespace(instrument=SimpleNamespace(uid="u1", figi="f1", ticker="SBER", class_code="TQBR", lot=10, currency="rub", api_trade_available_flag=True, buy_available_flag=True, sell_available_flag=True, instrument_type="share"))
        client.operations.get_portfolio.return_value = SimpleNamespace(
            total_amount_portfolio=SimpleNamespace(units=1000, nano=0, currency="rub"),
            total_amount_currencies=SimpleNamespace(units=1000, nano=0),
            daily_yield=SimpleNamespace(units=0, nano=0),
            positions=[SimpleNamespace(instrument_uid="u1", ticker="SBER", quantity=SimpleNamespace(units=30, nano=0), blocked_lots=SimpleNamespace(units=15, nano=0), average_position_price=None, current_price=None, expected_yield=None)],
        )
        client.operations.get_positions.return_value = SimpleNamespace(securities=[], futures=[])
        client.instruments.trading_schedules.return_value = SimpleNamespace(exchanges=[SimpleNamespace(days=[SimpleNamespace(date=now, is_trading_day=True, start_time=now - timedelta(hours=1), end_time=now + timedelta(hours=1))])])
        broker = TInvestBroker(token="t", account_id="a1", sandbox=True, client_factory=lambda: MagicMock(__enter__=lambda s: client, __exit__=lambda s, *a: False), sdk_module=sdk)
        broker._uid_lot_cache["u1"] = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR", lot=10)
        st = broker.get_account_state()
        self.assertEqual(st.positions["u1"].blocked_lots, 2)
        self.assertTrue(broker.is_trading_open("MOEX", now))
        self.assertTrue(broker.is_trading_open("MOEX", now))
        self.assertEqual(client.instruments.trading_schedules.call_count, 1)

    def test_sandbox_fingerprint_mismatch_ignores_stale_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s1 = EngineStateStore(tmp, "stub", "SBER", fail_closed=False)
            s1.config_fingerprint = "fp_old"
            s1.save(load_strategy("stub"), RiskManager(), TargetWeight("u1", Decimal("0.5"), "old"), "acc1")
            s2 = EngineStateStore(tmp, "stub", "SBER", fail_closed=False)
            self.assertIsNone(s2.load(load_strategy("stub"), RiskManager(), expected_account_id="acc1", expected_fingerprint="fp_new"))

    def test_fx_inverse_cross_and_session_assigned_limit(self) -> None:
        client = MagicMock()
        client.instruments.find_instrument.side_effect = lambda query: SimpleNamespace(instruments=[SimpleNamespace(uid=f"uid-{query}", ticker=query)])
        client.market_data.get_last_prices.side_effect = lambda instrument_id: SimpleNamespace(last_prices=[SimpleNamespace(price=SimpleNamespace(units=100 if "USD" in instrument_id[0] else 110, nano=0))])
        self.assertEqual(fetch_fx_rate(client, "RUB", "USD"), Decimal("0.01"))
        self.assertEqual(fetch_fx_rate(client, "USD", "EUR"), Decimal("100") / Decimal("110"))
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="SBER", class_code="TQBR")
        client.market_data.get_trading_status.return_value = SimpleNamespace(api_trade_available_flag=True, limit_order_available_flag=True, market_order_available_flag=True, trading_status="SESSION_ASSIGNED")
        assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.LIMIT, Decimal("10")), inst, sandbox=False)
        with self.assertRaises(PreSubmitBrokerError):
            assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.MARKET), inst, sandbox=False)
        dec = RiskManager(RiskConfig()).evaluate(TargetWeight("u1", Decimal("0.5"), "t"), AccountState("a", Decimal("100"), Decimal("100"), "RUB", {}), Decimal("0"), schedule_open_override=True)
        self.assertTrue(dec.approved)

"""Regression tests for Round 8 findings."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import t_tech.invest as real_sdk
from t_invest_bot.broker.base import BrokerError
from t_invest_bot.broker.paper import PaperBroker
from t_invest_bot.broker.tinvest.limits import assert_max_lots
from t_invest_bot.broker.tinvest.orders import assert_tradable
from t_invest_bot.emulator.runner import run_emulation
from t_invest_bot.engine import EngineConfig, TradingEngine
from t_invest_bot.engine_state import EngineStateStore
from t_invest_bot.models import AccountState, Bar, InstrumentInfo, OrderRequest, OrderResult, OrderSide, OrderStatus, OrderType, StrategyContext, TargetWeight
from t_invest_bot.risk import RiskConfig, RiskManager
from t_invest_bot.strategy.base import Strategy
from t_invest_bot.strategy.indicators import daily_vol_20d, efficiency_ratio_days


class Round8FixesTests(unittest.TestCase):
    def test_btcusdperp_fx_conversion_and_get_max_lots(self) -> None:
        btc = InstrumentInfo(uid="u-btc", figi="f1", ticker="BTCUSDperp", class_code="SPBFUT", currency="USD", notional_currency="USD", min_price_increment=Decimal("0.1"), min_price_increment_amount=Decimal("0.00001"), instrument_type="futures")
        self.assertEqual(btc.lot_notional(Decimal("50000"), fx_rate=Decimal("100")), Decimal("500.00000"))
        client = MagicMock()
        client.orders.get_max_lots.return_value = SimpleNamespace(buy_limits=SimpleNamespace(buy_max_lots=2), buy_margin_limits=None)
        with self.assertRaises(BrokerError):
            assert_max_lots(client, real_sdk, "acc", OrderRequest("u-btc", OrderSide.BUY, 3, OrderType.MARKET))

    def test_trading_status_session_open_dealer_and_close(self) -> None:
        inst = InstrumentInfo(uid="u1", figi="f1", ticker="BTCUSDperp", class_code="SPBFUT")
        client = MagicMock()
        client.market_data.get_trading_status.return_value = SimpleNamespace(api_trade_available_flag=True, market_order_available_flag=True, limit_order_available_flag=True, trading_status=real_sdk.SecurityTradingStatus.SECURITY_TRADING_STATUS_SESSION_OPEN)
        assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.MARKET), inst, sandbox=False)
        client.market_data.get_trading_status.return_value = SimpleNamespace(api_trade_available_flag=True, market_order_available_flag=True, limit_order_available_flag=True, trading_status=real_sdk.SecurityTradingStatus.SECURITY_TRADING_STATUS_DEALER_NORMAL_TRADING)
        assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.LIMIT, Decimal("10")), inst, sandbox=False)
        with self.assertRaises(BrokerError):
            assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.MARKET), inst, sandbox=False)
        client.market_data.get_trading_status.return_value = SimpleNamespace(api_trade_available_flag=True, market_order_available_flag=True, limit_order_available_flag=True, trading_status=real_sdk.SecurityTradingStatus.SECURITY_TRADING_STATUS_SESSION_CLOSE)
        with self.assertRaises(BrokerError):
            assert_tradable(client, OrderRequest("u1", OrderSide.BUY, 1, OrderType.MARKET), inst, sandbox=False)

    def test_reject_circuit_breaker_and_config_fingerprint_mismatch(self) -> None:
        broker = PaperBroker()
        inst = broker.get_instrument("SBER", "TQBR")
        t0 = datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc)
        broker.seed_bars(inst.uid, [Bar(t0, Decimal("100"), Decimal("100"), Decimal("100"), Decimal("100"), 1)])
        broker.place_order = MagicMock(return_value=OrderResult("o1", inst.uid, OrderSide.BUY, 1, 0, None, OrderStatus.REJECTED, "no margin"))  # type: ignore[method-assign]
        class _S(Strategy):
            name, timeframe = "s1", "1h"
            def on_bar(self, bar: Bar, context: StrategyContext) -> TargetWeight | None:
                return TargetWeight(context.instrument.uid, Decimal("0.5"))
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "s1_SBER_TQBR.json").write_text('{"schema_version": 2, "account_id": "paper-account", "config_fingerprint": "oldfp"}', encoding="utf-8")
            with self.assertRaises(RuntimeError):
                EngineStateStore(tmp, "s1", "SBER", fail_closed=True, class_code="TQBR").load(_S(), RiskManager(), "paper-account", expected_fingerprint="newfp")
            Path(tmp, "s1_SBER_TQBR.json").unlink()
            eng = TradingEngine(_S(), broker, RiskManager(RiskConfig(enforce_schedule=False)), EngineConfig("SBER", "TQBR", state_dir=tmp, fail_closed_state=True))
            eng._state_store.save(_S(), eng.risk_manager, None, "paper-account")
            eng.step()
            eng.step()
        self.assertEqual(broker.place_order.call_count, 1)

    def test_order_request_validation_emulator_uid_and_gap_indicators(self) -> None:
        with self.assertRaises(ValueError):
            OrderRequest("u1", OrderSide.BUY, True, OrderType.MARKET)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            OrderRequest("u1", OrderSide.BUY, 1, OrderType.MARKET, client_order_id="not-a-uuid")
        t0 = datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc)
        bars = [Bar(t0 + timedelta(hours=i * 2), Decimal("100") + Decimal(i), Decimal("101") + Decimal(i), Decimal("99") + Decimal(i), Decimal("100") + Decimal(i), 1) for i in range(25)]
        ts = [b.timestamp for b in bars]
        cs = [float(b.close) for b in bars]
        er = efficiency_ratio_days(ts, cs, 1)
        vol = daily_vol_20d(cs, window=24, timestamps=ts)
        self.assertIsNotNone(er)
        self.assertIsNotNone(vol)
        class _BadUid(Strategy):
            name, timeframe = "bad", "1h"
            def on_bar(self, bar: Bar, context: StrategyContext) -> TargetWeight | None:
                return TargetWeight("wrong-uid", Decimal("0.5"))
        with self.assertRaises(ValueError):
            run_emulation(bars, _BadUid(), warmup_bars=1)


if __name__ == "__main__":
    unittest.main()

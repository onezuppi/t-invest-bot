"""CLI entrypoint for running strategies in paper, sandbox, or live mode."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from decimal import Decimal

from t_invest_bot.bootstrap import auto_max_leverage, create_strategy
from t_invest_bot.broker.base import BrokerAdapter
from t_invest_bot.broker.paper import PaperBroker
from t_invest_bot.broker.tinvest import TInvestBroker
from t_invest_bot.cli_args import build_parser, parse_hhmm, validate_args
from t_invest_bot.engine import EngineConfig, TradingEngine
from t_invest_bot.engine_state import reconcile_pending_order
from t_invest_bot.risk import RiskConfig, RiskManager


def build_broker(mode: str, account_id: str | None = None, confirm_live: bool = False, confirm_margin_trade: bool = False) -> BrokerAdapter:
    """Instantiate the broker adapter for the requested mode."""
    if mode == "paper":
        return PaperBroker()
    if mode == "sandbox":
        return TInvestBroker(sandbox=True, account_id=account_id, confirm_margin_trade=confirm_margin_trade)
    if mode == "live":
        return TInvestBroker(sandbox=False, account_id=account_id, confirm_live=confirm_live, confirm_margin_trade=confirm_margin_trade)
    raise ValueError(f"Unsupported mode: {mode!r}")


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    validate_args(parser, args)

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    strategy = create_strategy(args.strategy, leverage=args.leverage)
    broker = build_broker(args.mode, account_id=args.account_id, confirm_live=args.confirm_live, confirm_margin_trade=args.confirm_margin_trade)
    risk_manager = RiskManager(
        RiskConfig(
            max_leverage=Decimal(str(auto_max_leverage(args.leverage, args.max_leverage))),
            max_daily_loss_pct=Decimal(str(args.max_daily_loss)),
            enforce_schedule=not args.no_schedule_guard,
            schedule_profile=args.schedule_profile,
            schedule_start_msk=parse_hhmm(args.schedule_start),
            schedule_end_msk=parse_hhmm(args.schedule_end),
        )
    )
    engine = TradingEngine(
        strategy=strategy,
        broker=broker,
        risk_manager=risk_manager,
        config=EngineConfig(
            ticker=args.ticker,
            class_code=args.class_code,
            lookback_bars=getattr(strategy, "required_bars", 100),
            poll_interval_seconds=args.interval,
            state_dir=args.state_dir,
            fail_closed_state=(args.mode == "live"),
        ),
    )

    if args.init_state or args.reset_kill_switch:
        engine._state_store.acquire_lock()
        try:
            if args.init_state:
                sf = engine._state_store._state_file
                if sf is not None and sf.exists():
                    parser.error(f"State file already exists: {sf}; refusing to overwrite")
                engine._state_store.save(strategy, risk_manager, None, args.account_id or "")
                engine._state_store.write_heartbeat()
                return 0
            uid = broker.get_instrument(args.ticker, args.class_code).uid
            if broker.get_open_orders(uid):
                parser.error("Cannot reset kill-switch while open orders exist")
            engine._state_store.load(strategy, risk_manager, expected_account_id=args.account_id or "", expected_fingerprint=engine._config_fp)
            outcome, _ = reconcile_pending_order(broker, engine._state_store, strategy, risk_manager, None, args.account_id or "")
            if outcome in ("ACTIVE", "UNKNOWN", "PARTIAL_TERMINAL"):
                parser.error(f"Cannot reset kill-switch with pending order outcome={outcome}")
            acct = broker.get_account_state()
            if any(p.quantity_lots != 0 or p.blocked_lots > 0 or p.fractional_qty != Decimal("0") for p in acct.positions.values() if p.instrument_id == uid):
                parser.error("Cannot reset kill-switch while open positions or blocked lots exist")
            risk_manager.reset_kill_switch()
            engine._state_store.clear_pending()
            engine._state_store.reject_circuit_breaker = False
            engine._state_store.last_rejected_fp = ""
            engine._state_store.save(strategy, risk_manager, None, args.account_id or "")
            return 0
        finally:
            engine._state_store.release_lock()

    if args.loop and not args.once:
        engine.run_loop(max_iterations=args.max_iterations)
    else:
        engine.run_once()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

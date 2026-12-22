"""CLI argument parser and environment variable helpers."""

from __future__ import annotations

import argparse
import math
import os
from datetime import time

from t_invest_bot.models import is_futures_class_code


def env_bool(name: str, default: bool = False) -> bool:
    """Parse boolean environment variable."""
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def parse_hhmm(raw: str) -> time:
    """Parse HH:MM string into a `datetime.time`."""
    hh, mm = raw.strip().split(":", 1)
    return time(int(hh), int(mm))


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser with TINVEST_* env var fallbacks."""
    parser = argparse.ArgumentParser(
        prog="t-invest-bot",
        description="Run a T-Investments trading strategy in paper, sandbox, or live mode.",
    )
    parser.add_argument("--mode", choices=("paper", "sandbox", "live"), default=os.environ.get("TINVEST_MODE", "paper"))
    parser.add_argument("--strategy", default=os.environ.get("TINVEST_STRATEGY") or None)
    parser.add_argument("--ticker", default=os.environ.get("TINVEST_TICKER") or None)
    parser.add_argument("--class-code", default=os.environ.get("TINVEST_CLASS_CODE") or None)
    parser.add_argument("--account-id", default=os.environ.get("TINVEST_ACCOUNT_ID") or None)

    run_group = parser.add_mutually_exclusive_group()
    run_group.add_argument("--once", action="store_true")
    run_group.add_argument("--loop", action="store_true", default=env_bool("TINVEST_LOOP", False))

    parser.add_argument("--interval", type=float, default=os.environ.get("TINVEST_INTERVAL", "60.0"))
    parser.add_argument("--max-iterations", type=int, default=None)
    parser.add_argument("--leverage", type=float, default=os.environ.get("TINVEST_LEVERAGE", "1.0"))
    parser.add_argument("--max-leverage", type=float, default=os.environ.get("TINVEST_MAX_LEVERAGE", "0"))
    parser.add_argument("--max-daily-loss", type=float, default=os.environ.get("TINVEST_MAX_DAILY_LOSS", "0.05"))
    parser.add_argument(
        "--schedule-profile",
        choices=("spb_crypto", "moex_forts", "custom"),
        default=os.environ.get("TINVEST_SCHEDULE_PROFILE", "spb_crypto"),
    )
    parser.add_argument("--schedule-start", default=os.environ.get("TINVEST_SCHEDULE_START", "07:00"))
    parser.add_argument("--schedule-end", default=os.environ.get("TINVEST_SCHEDULE_END", "23:45"))
    parser.add_argument("--no-schedule-guard", action="store_true", default=env_bool("TINVEST_NO_SCHEDULE_GUARD", False))
    parser.add_argument("--state-dir", default=os.environ.get("TINVEST_STATE_DIR") or None)
    parser.add_argument("--confirm-live", action="store_true", default=env_bool("TINVEST_CONFIRM_LIVE", False))
    parser.add_argument("--confirm-margin-trade", action="store_true", default=env_bool("TINVEST_CONFIRM_MARGIN_TRADE", False))
    admin_group = parser.add_mutually_exclusive_group()
    admin_group.add_argument("--init-state", action="store_true", help="Initialize state/heartbeat without trading and exit.")
    admin_group.add_argument("--reset-kill-switch", action="store_true", help="Reset latched kill-switch in state and exit.")
    parser.add_argument("--log-level", default=os.environ.get("TINVEST_LOG_LEVEL", "INFO"))
    return parser


def validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Validate numeric and schedule CLI arguments."""
    if args.mode not in ("paper", "sandbox", "live"):
        parser.error(f"Invalid --mode: {args.mode!r}")
    if args.schedule_profile not in ("spb_crypto", "moex_forts", "custom"):
        parser.error(f"Invalid --schedule-profile: {args.schedule_profile!r}")
    if args.log_level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        parser.error(f"Invalid --log-level: {args.log_level!r}")
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error("--interval must be finite and > 0")
    if not math.isfinite(args.leverage) or args.leverage < 0:
        parser.error("--leverage must be finite and >= 0")
    if not math.isfinite(args.max_leverage) or args.max_leverage < 0:
        parser.error("--max-leverage must be finite and >= 0")
    if not math.isfinite(args.max_daily_loss) or args.max_daily_loss <= 0 or args.max_daily_loss > 1:
        parser.error("--max-daily-loss must be finite and in (0, 1]")
    if (args.init_state or args.reset_kill_switch) and not args.state_dir:
        parser.error("--init-state and --reset-kill-switch require --state-dir")
    if args.mode == "live":
        if not args.confirm_live: parser.error("Live mode requires --confirm-live or TINVEST_CONFIRM_LIVE=true")
        if not args.account_id: parser.error("Live mode requires --account-id or TINVEST_ACCOUNT_ID")
        if not args.ticker: parser.error("Live mode requires --ticker or TINVEST_TICKER")
        if not args.strategy: parser.error("Live mode requires --strategy or TINVEST_STRATEGY")
        if not args.class_code: parser.error("Live mode requires --class-code or TINVEST_CLASS_CODE")
        if is_futures_class_code(args.class_code) and not args.confirm_margin_trade:
            parser.error("Live futures mode requires --confirm-margin-trade or TINVEST_CONFIRM_MARGIN_TRADE=true")
        if not args.state_dir: parser.error("Live mode requires --state-dir or TINVEST_STATE_DIR")
    else:
        args.strategy = args.strategy or "stub"
        args.ticker = args.ticker or "SBER"
    try:
        parse_hhmm(args.schedule_start)
        parse_hhmm(args.schedule_end)
    except Exception as exc:
        parser.error(f"Invalid schedule HH:MM format: {exc}")

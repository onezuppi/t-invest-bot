"""CLI entrypoint for bar-by-bar strategy emulation and JSONL experiment logging."""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from t_invest_bot.bootstrap import auto_max_leverage, create_strategy
from t_invest_bot.emulator.data import file_sha256, load_bars_from_csv, validate_bars
from t_invest_bot.emulator.runner import EmulationReport, run_emulation


def _append_summary(path: str, report: EmulationReport, csv_path: str, leverage: float, spread_bps: float, verdict: str, timeframe: str = "1h") -> None:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "id": f"{datetime.now(timezone.utc).date().isoformat()}_{report.strategy_name}_lev{leverage}",
        "date": datetime.now(timezone.utc).date().isoformat(),
        "strategy": report.strategy_name,
        "params": {"leverage": leverage},
        "data": {
            "ticker": report.ticker,
            "timeframe": timeframe,
            "start": report.start_ts.isoformat(),
            "end": report.end_ts.isoformat(),
            "bars": report.bars_replayed,
            "file": Path(csv_path).name,
            "sha256": file_sha256(csv_path),
        },
        "costs": {"spread_bps": spread_bps, "slippage_bps": 0},
        "metrics": {
            "ret_pct": report.ret_pct,
            "max_dd_pct": report.max_dd_pct,
            "orders": report.orders_filled,
            "final_weight": report.final_weight,
        },
        "verdict": verdict,
    }
    with out.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    """Run historical bar-by-bar emulation and optionally append summary JSONL."""
    parser = argparse.ArgumentParser(prog="t-invest-emulator")
    parser.add_argument("--csv", required=True, help="Path to 1h OHLCV CSV file.")
    parser.add_argument("--strategy", default="tsmom_b237", help="Strategy name or dotted path.")
    parser.add_argument("--ticker", default="BTCUSDperp", help="Instrument ticker.")
    parser.add_argument("--days", type=int, default=90, help="Replay last N calendar days after warmup.")
    parser.add_argument("--cash", type=float, default=1_000_000.0, help="Initial paper cash.")
    parser.add_argument("--spread-bps", type=float, default=4.0, help="Simulated half-spread in bps.")
    parser.add_argument("--leverage", type=float, default=1.0, help="Leverage multiplier.")
    parser.add_argument("--timeframe", default="1h", help="Expected bar timeframe (e.g. 1h).")
    parser.add_argument("--summary-out", default=None, help="Optional JSONL path for experiment summary.")
    parser.add_argument("--verdict", default="", help="Optional short verdict for --summary-out.")
    args = parser.parse_args(argv)
    if args.days <= 0:
        parser.error("--days must be > 0")
    if not math.isfinite(args.cash) or args.cash <= 0:
        parser.error("--cash must be finite and > 0")
    if not math.isfinite(args.spread_bps) or args.spread_bps < 0:
        parser.error("--spread-bps must be finite and >= 0")
    if not math.isfinite(args.leverage) or args.leverage <= 0:
        parser.error("--leverage must be finite and > 0")

    all_bars = load_bars_from_csv(args.csv)
    validate_bars(all_bars, timeframe=args.timeframe)
    strategy = create_strategy(args.strategy, leverage=args.leverage)
    if args.timeframe != strategy.timeframe:
        raise SystemExit(f"CSV timeframe {args.timeframe!r} != strategy timeframe {strategy.timeframe!r}")
    req = getattr(strategy, "required_bars", 100)
    cutoff = all_bars[-1].timestamp - timedelta(days=args.days)
    replay_start = next((i for i, b in enumerate(all_bars) if b.timestamp >= cutoff), len(all_bars) - 1)
    if replay_start < req:
        raise SystemExit(f"Insufficient history for warmup: need >= {req} bars before replay window, got {replay_start}")
    warmup_start = replay_start - req

    report = run_emulation(
        bars=all_bars[warmup_start:],
        strategy=strategy,
        ticker=args.ticker,
        warmup_bars=replay_start - warmup_start,
        initial_cash=Decimal(str(args.cash)),
        spread_bps=Decimal(str(args.spread_bps)),
        max_leverage=Decimal(str(auto_max_leverage(args.leverage))),
    )

    print(f"Strategy={report.strategy_name} | Ticker={report.ticker} | Window={report.start_ts.isoformat()} .. {report.end_ts.isoformat()} ({report.bars_replayed} bars)")
    print(f"Orders={report.orders_filled} | Ret={report.ret_pct:.2f}% | MaxDD={report.max_dd_pct:.2f}% | FinalWeight={report.final_weight:+.4f} | Equity={report.final_equity}")
    if args.summary_out:
        _append_summary(args.summary_out, report, args.csv, args.leverage, args.spread_bps, args.verdict, timeframe=args.timeframe)
    for ev in report.events[-10:]:
        o = ev.order
        print(f"  {ev.timestamp.isoformat()} | open={ev.open_price} | {o.side.value:4s} {o.executed_lots} lots @ {o.executed_price} | target_w={ev.target_weight} | eq={ev.equity:.2f}")
    return 0

"""Bar-by-bar emulation runner without look-ahead bias (signal on t -> fill on t+1 open)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from t_invest_bot.broker.paper import PaperBroker, PaperBrokerConfig
from t_invest_bot.emulator.data import validate_bars
from t_invest_bot.execution import liquidate_all_positions, rebalance_to_weight
from t_invest_bot.models import Bar, InstrumentInfo, OrderResult, OrderStatus, OrderType, StrategyContext
from t_invest_bot.risk import RiskConfig, RiskManager
from t_invest_bot.strategy.base import Strategy


@dataclass(frozen=True, slots=True)
class EmulationEvent:
    """Recorded rebalance or order fill during bar-by-bar emulation."""

    timestamp: datetime
    open_price: Decimal
    target_weight: Decimal | None
    order: OrderResult | None
    equity: Decimal


@dataclass(frozen=True, slots=True)
class EmulationReport:
    """Summary metrics and events from a bar-by-bar emulation run."""

    strategy_name: str
    ticker: str
    start_ts: datetime
    end_ts: datetime
    bars_replayed: int
    signals_emitted: int
    orders_filled: int
    initial_equity: Decimal
    final_equity: Decimal
    ret_pct: float
    max_dd_pct: float
    final_weight: float
    events: list[EmulationEvent]
    max_intrabar_dd_pct: float = 0.0


def run_emulation(
    bars: list[Bar],
    strategy: Strategy,
    ticker: str = "BTCUSDperp",
    class_code: str = "SPBFUT",
    warmup_bars: int | None = None,
    initial_cash: Decimal = Decimal("1000000"),
    spread_bps: Decimal = Decimal("4"),
    slippage_bps: Decimal = Decimal("0"),
    enforce_schedule: bool = False,
    max_daily_loss_pct: Decimal = Decimal("1.0"),
    max_leverage: Decimal = Decimal("1.0"),
) -> EmulationReport:
    """Replay bars one by one: signal on closed bar t executes at bar t+1 open."""
    validate_bars(bars, timeframe=getattr(strategy, "timeframe", None))
    warmup = warmup_bars if warmup_bars is not None else getattr(strategy, "required_bars", 100)
    if len(bars) <= warmup:
        raise ValueError(f"Need > {warmup} bars for warmup + replay, got {len(bars)}")

    broker = PaperBroker(PaperBrokerConfig(initial_cash=initial_cash, spread_bps=spread_bps, slippage_bps=slippage_bps, overnight_carry_bps=Decimal("0")))
    inst = InstrumentInfo(uid=f"emu-{ticker}", figi=f"EMU_{ticker}", ticker=ticker, class_code=class_code, name=f"Emulated {ticker}", currency="RUB", lot=1)
    risk_manager = RiskManager(RiskConfig(max_leverage=max_leverage, max_daily_loss_pct=max_daily_loss_pct, min_delta_weight=Decimal("0.02"), enforce_schedule=enforce_schedule))
    broker.register_instrument(inst)
    events: list[EmulationEvent] = []
    equities: list[float] = [float(initial_cash)]
    peak, max_dd, peak_intra, max_intra_dd, signals_emitted, orders_filled, last_weight = float(initial_cash), 0.0, float(initial_cash), 0.0, 0, 0, 0.0
    pending_target = None
    started = False

    # Warm up stateful strategies (e.g. w_hist / ORB state) without executing orders
    for idx in range(warmup):
        w_bar = bars[idx]
        broker.push_bar(inst.uid, w_bar)
        hist = bars[max(0, idx + 1 - warmup) : idx + 1]
        ctx = StrategyContext(account=broker.get_account_state(), instrument=inst, orderbook=broker.get_orderbook(inst.uid), history=hist)
        if not started:
            strategy.on_start(ctx)
            started = True
        w_sig = strategy.on_bar(w_bar, ctx)
        if w_sig is not None:
            if w_sig.instrument_id != inst.uid:
                raise ValueError(f"Signal instrument_id {w_sig.instrument_id!r} != {inst.uid!r}")
            pending_target = w_sig

    for bar in bars[warmup:]:
        # 1) Check kill-switch and execute pending signal at bar t open (no same-bar look-ahead)
        order, applied_target = None, None
        open_bar = Bar(bar.timestamp, bar.open, bar.open, bar.open, bar.open, bar.volume, True)
        broker.push_bar(inst.uid, open_bar)
        acct_open = broker.get_account_state()
        if risk_manager.check_daily_loss(acct_open) is not None:
            if any(p.quantity_lots != 0 for p in acct_open.positions.values()):
                order = liquidate_all_positions(broker, acct_open)
                applied_target = Decimal("0")
            pending_target = None
        elif pending_target is not None:
            cur_w = _weight(acct_open, inst, bar.open)
            decision = risk_manager.evaluate(pending_target, acct_open, cur_w, now=bar.timestamp)
            if decision.approved:
                order = rebalance_to_weight(broker, inst, acct_open, bar.open, decision.target_weight, OrderType.MARKET)
                applied_target = decision.target_weight
                pending_target = None
            elif "schedule" not in decision.reason.lower():
                pending_target = None
        broker._bars[inst.uid][-1] = bar

        # 2) Mark-to-market at bar t close and evaluate strategy on closed bar t
        acct = broker.get_account_state()
        eq = float(acct.equity)
        equities.append(eq)
        peak = max(peak, eq)
        max_dd = min(max_dd, ((eq - peak) / peak) * 100.0 if peak > 0 else 0.0)
        pos_c = acct.positions.get(inst.uid)
        worst_px = (min(bar.open, bar.low) if pos_c.quantity_lots > 0 else max(bar.open, bar.high)) if (pos_c and pos_c.quantity_lots != 0) else bar.close
        worst_eq = eq + (float(Decimal(pos_c.quantity_lots) * (inst.lot_notional(worst_px) - inst.lot_notional(bar.close))) if (pos_c and pos_c.quantity_lots != 0) else 0.0)
        peak_intra = max(peak_intra, float(acct_open.equity), eq)
        max_intra_dd = min(max_intra_dd, ((float(acct_open.equity) - peak_intra) / peak_intra) * 100.0, ((worst_eq - peak_intra) / peak_intra) * 100.0) if peak_intra > 0 else 0.0
        last_weight = float(_weight(acct, inst, bar.close))

        if order is not None:
            if order.status == OrderStatus.FILLED:
                orders_filled += 1
            events.append(EmulationEvent(bar.timestamp, bar.open, applied_target, order, acct.equity))

        ctx = StrategyContext(account=acct, instrument=inst, orderbook=broker.get_orderbook(inst.uid), history=broker.get_candles(inst.uid, strategy.timeframe, max(warmup, 100)))
        if not started:
            strategy.on_start(ctx)
            started = True
        sig = strategy.on_bar(bar, ctx)
        if sig is not None:
            if sig.instrument_id != inst.uid:
                raise ValueError(f"Signal instrument_id {sig.instrument_id!r} != {inst.uid!r}")
            signals_emitted += 1
            pending_target = sig

    if started:
        strategy.on_stop()
    return EmulationReport(
        strategy_name=strategy.name, ticker=ticker, start_ts=bars[warmup].timestamp, end_ts=bars[-1].timestamp,
        bars_replayed=len(bars) - warmup, signals_emitted=signals_emitted, orders_filled=orders_filled,
        initial_equity=initial_cash, final_equity=Decimal(f"{equities[-1]:.2f}"),
        ret_pct=round(((equities[-1] / float(initial_cash)) - 1.0) * 100.0, 2),
        max_dd_pct=round(max_dd, 2), final_weight=round(last_weight, 4), events=events,
        max_intrabar_dd_pct=round(max_intra_dd, 2),
    )


def _weight(acct, inst: InstrumentInfo, price: Decimal) -> Decimal:
    if acct.equity <= Decimal("0"):
        return Decimal("0")
    pos = acct.positions.get(inst.uid)
    return (Decimal(pos.quantity_lots) * inst.lot_notional(price) / acct.equity) if pos else Decimal("0")

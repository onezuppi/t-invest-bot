"""TradingEngine loop unifying Strategy, RiskManager, and BrokerAdapter."""

from __future__ import annotations

import hashlib
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from t_invest_bot.broker.base import BrokerAdapter, OrderNotSentError, PreSubmitBrokerError
from t_invest_bot.broker.tinvest.sdk import rpc_deadline_budget
from t_invest_bot.engine_state import EngineStateStore, reconcile_pending_order
from t_invest_bot.execution import compute_current_weight, install_signal_handlers, liquidate_all_positions, poll_expected_lots, rebalance_to_weight, restore_signal_handlers
from t_invest_bot.models import AccountState, InstrumentInfo, OrderResult, OrderType, StrategyContext, TargetWeight
from t_invest_bot.risk import RiskManager
from t_invest_bot.schedule import resolve_schedule_override
from t_invest_bot.strategy.base import Strategy

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class EngineConfig:
    """Runtime configuration for TradingEngine."""
    ticker: str; class_code: str | None = None; lookback_bars: int = 100
    poll_interval_seconds: float = 60.0; order_type: OrderType = OrderType.MARKET
    state_dir: str | None = None; fail_closed_state: bool = False


class TradingEngine:
    """Orchestrates market data polling, strategy evaluation, risk checks, and execution."""
    def __init__(self, strategy: Strategy, broker: BrokerAdapter, risk_manager: RiskManager, config: EngineConfig) -> None:
        self.strategy, self.broker, self.risk_manager, self.config = strategy, broker, risk_manager, config
        self._started, self._state_loaded, self._market_closed_logged = False, False, False
        self._stop_event, self._last_account_id = threading.Event(), ""
        self._state_store = EngineStateStore(config.state_dir, strategy.name, config.ticker, fail_closed=config.fail_closed_state, class_code=config.class_code)
        self._last_target_signal: TargetWeight | None = None
        self._last_processed_bar_ts: datetime | None = None
        self._last_instrument: InstrumentInfo | None = None
        rc = risk_manager.config
        strat_fp = strategy.config_fingerprint() if hasattr(strategy, "config_fingerprint") else strategy.name
        fp_src = f"{strat_fp}:{config.ticker}:{config.class_code}:{config.order_type.value}:{rc.max_leverage}:{rc.max_daily_loss_pct}:{rc.min_delta_weight}:{rc.enforce_schedule}:{rc.schedule_profile}:{rc.schedule_start_msk}:{rc.schedule_end_msk}"
        self._config_fp = hashlib.sha256(fp_src.encode()).hexdigest()[:16]
        self._state_store.config_fingerprint = self._config_fp
    def request_stop(self) -> None: self._stop_event.set()
    def run_once(self) -> OrderResult | None:
        """Execute a single bar evaluation and rebalance step."""
        self._state_store.acquire_lock()
        try: return self.step()
        finally:
            if self._state_loaded: self._state_store.save(self.strategy, self.risk_manager, self._last_target_signal, self._last_account_id)
            self._shutdown_strategy(); self._state_store.release_lock()

    def step(self) -> OrderResult | None:
        """Run one account/kill-switch -> market data -> strategy -> risk -> order cycle."""
        account = self.broker.get_account_state()
        if account.account_id: self._last_account_id = account.account_id
        if not self._state_loaded:
            self._last_target_signal = self._state_store.load(self.strategy, self.risk_manager, expected_account_id=account.account_id, expected_fingerprint=self._config_fp)
            if self._state_store.last_bar_ts: self._last_processed_bar_ts = datetime.fromisoformat(self._state_store.last_bar_ts)
            self._state_loaded = True
        if self.risk_manager.check_daily_loss(account) is not None:
            self._state_store.save(self.strategy, self.risk_manager, self._last_target_signal, account.account_id); return self._liquidate(account)
        now_utc, cached_inst = datetime.now(timezone.utc), self._last_instrument
        if cached_inst is None:
            try: cached_inst = self.broker.get_instrument(self.config.ticker, self.config.class_code); self._last_instrument = cached_inst
            except Exception:
                if self.risk_manager.is_within_schedule(now_utc, schedule_open_override=resolve_schedule_override(self.broker, self.risk_manager.config, "", now_utc, self.config.fail_closed_state)): raise
                logger.warning("instrument_lookup_failed ticker=%s; failing closed", self.config.ticker, exc_info=True)
                return self._closed_step(None, account)
        if not self.risk_manager.is_within_schedule(now_utc, schedule_open_override=resolve_schedule_override(self.broker, self.risk_manager.config, getattr(cached_inst, "exchange", ""), now_utc, self.config.fail_closed_state)):
            return self._closed_step(cached_inst, account)
        self._market_closed_logged = False
        instrument = self.broker.get_instrument(self.config.ticker, self.config.class_code); self._last_instrument = instrument
        bars = [b for b in self.broker.get_candles(instrument.uid, self.strategy.timeframe, self.config.lookback_bars) if b.is_complete]
        if not bars: logger.warning("no_closed_bars ticker=%s timeframe=%s", instrument.ticker, self.strategy.timeframe); return None
        orderbook, latest_bar = self.broker.get_orderbook(instrument.uid), bars[-1]
        ref_price = orderbook.mid_price or latest_bar.close

        context = StrategyContext(account=account, instrument=instrument, orderbook=orderbook, history=bars)
        if not self._started: self.strategy.on_start(context); self._started = True
        signal_out = None
        if self._last_processed_bar_ts != latest_bar.timestamp:
            signal_out, self._last_processed_bar_ts = self.strategy.on_bar(latest_bar, context), latest_bar.timestamp
            self._state_store.last_bar_ts = latest_bar.timestamp.isoformat()
        if signal_out is not None:
            if signal_out.instrument_id != instrument.uid: raise ValueError(f"Signal instrument_id {signal_out.instrument_id!r} != {instrument.uid!r}")
            self._last_target_signal = signal_out; self._state_store.save(self.strategy, self.risk_manager, self._last_target_signal, account.account_id)
        active_signal = signal_out or self._last_target_signal
        if active_signal is None: self._state_store.save(self.strategy, self.risk_manager, self._last_target_signal, account.account_id); return None
        if active_signal.instrument_id != instrument.uid: raise ValueError(f"Active signal instrument_id {active_signal.instrument_id!r} != {instrument.uid!r}")
        had_pending = bool(self._state_store.pending_order_id or self._state_store.pending_client_order_id)
        outcome, pending_res = self._reconcile_pending(instrument, account, active_signal, fp=f"{instrument.uid}:{latest_bar.timestamp.isoformat()}:{active_signal.weight}")
        if outcome == "PARTIAL_TERMINAL" or (had_pending and outcome == "NONE"): account = self.broker.get_account_state()
        elif outcome != "NONE": return pending_res
        if self.broker.get_open_orders(instrument.uid): logger.info("pending_order_exists ticker=%s; skipping rebalance", instrument.ticker); return None
        current_weight, eval_now = compute_current_weight(account, instrument, ref_price, broker=self.broker), datetime.now(timezone.utc)
        decision = self.risk_manager.evaluate(signal=active_signal, account=account, current_weight=current_weight, now=eval_now, schedule_open_override=resolve_schedule_override(self.broker, self.risk_manager.config, getattr(instrument, "exchange", ""), eval_now, self.config.fail_closed_state))
        if not decision.approved:
            if signal_out is not None: logger.info("signal_rejected strategy=%s reason=%s current_weight=%s", self.strategy.name, decision.reason, current_weight)
            self._state_store.save(self.strategy, self.risk_manager, self._last_target_signal, account.account_id); return None
        fp = f"{instrument.uid}:{latest_bar.timestamp.isoformat()}:{decision.target_weight}"
        if self._state_store.reject_circuit_breaker or self._state_store.last_rejected_fp == fp: logger.warning("order_suppressed_after_reject fp=%s", fp); return None
        client_oid, self._state_store.pending_order_fp = str(uuid.uuid4()), fp  # the ID is persisted by _on_chunk_cid, right before submission
        self._state_store.save(self.strategy, self.risk_manager, active_signal, account.account_id)
        logger.info("signal_approved strategy=%s ticker=%s current_weight=%s target_weight=%s", self.strategy.name, instrument.ticker, current_weight, decision.target_weight)
        def _on_chunk_cid(cid: str, cur_lots: int) -> None:
            self._state_store.mark_pending(cid, cur_lots)
            self._state_store.save(self.strategy, self.risk_manager, active_signal, account.account_id)
        try:
            with rpc_deadline_budget(time.monotonic() + 20.0):
                res = rebalance_to_weight(self.broker, instrument, account, ref_price, decision.target_weight, self.config.order_type, client_order_id=client_oid, verify_fill=self.config.fail_closed_state, on_cid=_on_chunk_cid, stop_event=self._stop_event)
        except OrderNotSentError:
            self._state_store.clear_pending(); self._state_store.save(self.strategy, self.risk_manager, self._last_target_signal, account.account_id); raise
        except PreSubmitBrokerError:
            self._state_store.clear_pending()
            self._state_store.last_rejected_fp = fp; self._state_store.save(self.strategy, self.risk_manager, self._last_target_signal, account.account_id); raise
        if res is None or res.status.value in ("FILLED", "CANCELLED", "REJECTED"):
            self._state_store.clear_pending()
            if res is not None and res.status.value in ("CANCELLED", "REJECTED") and res.executed_lots == 0:
                self._state_store.last_rejected_fp = fp
                if self.config.fail_closed_state: self._state_store.reject_circuit_breaker = True
        elif res.status.value == "UNKNOWN": self._state_store.pending_order_id = res.order_id; self._state_store.reject_circuit_breaker = True
        else: self._state_store.pending_order_id = res.order_id
        self._state_store.save(self.strategy, self.risk_manager, active_signal, account.account_id); return res

    def run_loop(self, max_iterations: int | None = None) -> None:
        """Continuously execute steps until stopped or `max_iterations` is reached."""
        self._stop_event.clear(); self._state_store.acquire_lock()
        prev_handlers, iterations, consecutive_errors = install_signal_handlers(self.request_stop), 0, 0
        try:
            while not self._stop_event.is_set():
                try: self.step(); self._state_store.write_heartbeat(); consecutive_errors = 0
                except Exception:
                    consecutive_errors += 1; logger.exception("engine_step_failed strategy=%s ticker=%s count=%s", self.strategy.name, self.config.ticker, consecutive_errors)
                    if consecutive_errors >= 10: raise
                iterations += 1
                if (max_iterations is not None and iterations >= max_iterations) or self._stop_event.wait(timeout=self.config.poll_interval_seconds): break
        finally:
            restore_signal_handlers(prev_handlers)
            if self._state_loaded: self._state_store.save(self.strategy, self.risk_manager, self._last_target_signal, self._last_account_id)
            self._shutdown_strategy(); self._state_store.release_lock()

    def _own_instrument_uid(self) -> str:
        """Return the uid of the only instrument this engine may cancel orders for or liquidate."""
        if self._last_instrument is None: self._last_instrument = self.broker.get_instrument(self.config.ticker, self.config.class_code)
        return self._last_instrument.uid

    def _liquidate(self, account: AccountState, budget_seconds: float = 20.0) -> OrderResult | None:
        logger.error("kill_switch_triggered strategy=%s equity=%s daily_pnl=%s", self.strategy.name, account.equity, account.daily_pnl)
        deadline = time.monotonic() + budget_seconds
        with rpc_deadline_budget(deadline):
            uid = self._own_instrument_uid()
            pre_lots = self._state_store.pending_pre_lots
            outcome, pending_res = reconcile_pending_order(self.broker, self._state_store, self.strategy, self.risk_manager, self._last_target_signal, account.account_id)
            if outcome == "UNKNOWN": raise RuntimeError("Pending order state UNKNOWN during kill-switch; retrying on the next step")
            if outcome in ("FILLED", "PARTIAL_TERMINAL") and pre_lots is not None and pending_res is not None and pending_res.executed_lots > 0:
                exp = pre_lots + (pending_res.executed_lots if pending_res.side.value == "BUY" else -pending_res.executed_lots)
                if poll_expected_lots(self.broker, pending_res.instrument_id, exp, deadline=deadline, stop_event=self._stop_event) is None:
                    raise RuntimeError(f"Stale GetPortfolio after reconciled {outcome} order {pending_res.order_id} during kill-switch")
            open_orders = self.broker.get_open_orders(uid)
            reg_ids, stop_ids = [o.order_id for o in open_orders if not o.is_stop], {o.order_id for o in open_orders if o.is_stop}
            self.broker.cancel_all_orders(uid)
            for oid in reg_ids:
                for _ in range(30):
                    if self._stop_event.is_set() or time.monotonic() >= deadline: raise RuntimeError(f"Order {oid} poll aborted by stop/deadline")
                    st = self.broker.get_order_state(oid)
                    if st is not None and st.status.value in ("FILLED", "CANCELLED", "REJECTED"): break
                    self._stop_event.wait(timeout=max(0.0, min(0.05, deadline - time.monotonic())))
                else: raise RuntimeError(f"Order {oid} did not reach terminal state before liquidation")
            for _ in range(30):
                if self._stop_event.is_set() or time.monotonic() >= deadline: raise RuntimeError("Stop-order cancel poll aborted by stop/deadline")
                if not any(o.is_stop and o.order_id in stop_ids for o in self.broker.get_open_orders(uid)): break
                self._stop_event.wait(timeout=max(0.0, min(0.05, deadline - time.monotonic())))
            if self.broker.get_open_orders(uid): raise RuntimeError("Open orders remain after cancellation before liquidation")
            fresh = self.broker.get_account_state()
            def _save_cid(cid: str, pre_lots: int) -> None:
                self._state_store.mark_pending(cid, pre_lots); self._state_store.save(self.strategy, self.risk_manager, self._last_target_signal, fresh.account_id)
            try: res = liquidate_all_positions(self.broker, fresh, on_cid=_save_cid, deadline=deadline, stop_event=self._stop_event, instrument_id=uid)
            except PreSubmitBrokerError:
                self._state_store.clear_pending(); self._state_store.save(self.strategy, self.risk_manager, self._last_target_signal, fresh.account_id); raise
            self._state_store.clear_pending()
            self._state_store.save(self.strategy, self.risk_manager, self._last_target_signal, fresh.account_id); return res

    def _reconcile_pending(self, instrument: InstrumentInfo | None, account: AccountState, active_signal: TargetWeight | None, fp: str = "") -> tuple[str, OrderResult | None]:
        pre_lots, deadline = self._state_store.pending_pre_lots, time.monotonic() + 20.0
        with rpc_deadline_budget(deadline):
            outcome, pending_res = reconcile_pending_order(self.broker, self._state_store, self.strategy, self.risk_manager, active_signal, account.account_id, fp=fp)
            if outcome in ("FILLED", "CANCELLED", "REJECTED", "PARTIAL_TERMINAL") and self.config.fail_closed_state and pre_lots is not None and pending_res is not None and pending_res.executed_lots > 0:
                uid, exp = (instrument.uid if instrument is not None else pending_res.instrument_id), pre_lots + (pending_res.executed_lots if pending_res.side.value == "BUY" else -pending_res.executed_lots)
                if poll_expected_lots(self.broker, uid, exp, deadline=deadline, stop_event=self._stop_event) is None:
                    self._state_store.reject_circuit_breaker = True; self._state_store.save(self.strategy, self.risk_manager, active_signal, account.account_id)
                    raise RuntimeError(f"Stale GetPortfolio after reconciled {outcome} order {pending_res.order_id}: expected {exp} lots")
        return outcome, pending_res

    def _closed_step(self, instrument: InstrumentInfo | None, account: AccountState) -> OrderResult | None:
        if self._state_store.pending_order_id or self._state_store.pending_client_order_id:
            outcome, pending_res = self._reconcile_pending(instrument, account, self._last_target_signal)
            if outcome != "NONE": return pending_res
        if instrument is not None and not self._market_closed_logged:
            logger.info("market_closed ticker=%s exchange=%s", instrument.ticker, getattr(instrument, "exchange", "")); self._market_closed_logged = True
        self._state_store.save(self.strategy, self.risk_manager, self._last_target_signal, account.account_id); return None
    def _shutdown_strategy(self) -> None:
        if self._started: self.strategy.on_stop(); self._started = False

"""Persistent atomic state and heartbeat storage for TradingEngine."""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from t_invest_bot.models import TargetWeight
from t_invest_bot.risk import RiskManager
from t_invest_bot.strategy.base import Strategy

logger = logging.getLogger(__name__)
_SCHEMA_VERSION = 2
# PostOrder has a 5 s deadline. An order that is still unknown to the broker after this delay was never accepted.
_NOT_FOUND_GRACE_SEC = 30.0


def _safe_name(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", raw)


class EngineStateStore:
    """Atomically loads and saves engine, kill-switch, and strategy state to JSON."""

    def __init__(self, state_dir: str | None, strategy_name: str, ticker: str, fail_closed: bool = False, class_code: str | None = None) -> None:
        if fail_closed and not state_dir:
            raise RuntimeError("fail_closed=True requires a non-empty state_dir")
        self._dir = Path(state_dir) if state_dir else None
        cc_part = f"_{_safe_name(class_code)}" if class_code else ""
        fname = f"{_safe_name(strategy_name)}_{_safe_name(ticker)}{cc_part}.json"
        self._state_file = (self._dir / fname) if self._dir else None
        self._lock_file = (self._dir / f"{fname}.lock") if self._dir else None
        self._lock_fd: int | None = None
        self._heartbeat_file = (self._dir / "heartbeat") if self._dir else None
        self._fail_closed = fail_closed
        self.pending_order_id: str = ""
        self.pending_client_order_id: str = ""
        self.pending_order_fp: str = ""
        self.pending_pre_lots: int | None = None
        self.pending_since: float = 0.0
        self.last_rejected_fp: str = ""
        self.reject_circuit_breaker: bool = False
        self.last_bar_ts: str = ""
        self.config_fingerprint: str = ""

    def mark_pending(self, client_order_id: str, pre_lots: int) -> None:
        """Record an order that is about to be submitted."""
        self.pending_order_id, self.pending_client_order_id = "", client_order_id
        self.pending_pre_lots, self.pending_since = pre_lots, time.time()

    def clear_pending(self) -> None:
        """Forget the pending order after it reached a terminal state or was never sent."""
        self.pending_order_id = self.pending_client_order_id = self.pending_order_fp = ""
        self.pending_pre_lots, self.pending_since = None, 0.0

    def load(self, strategy: Strategy, risk_manager: RiskManager, expected_account_id: str = "", expected_fingerprint: str = "") -> TargetWeight | None:
        """Restore persisted kill-switch, strategy state, and last target signal."""
        if self._state_file is None:
            return None
        if not self._state_file.exists():
            if self._fail_closed:
                raise RuntimeError(f"Missing state file in fail-closed mode: {self._state_file}; run --init-state first")
            return None
        try:
            payload = json.loads(self._state_file.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("State JSON root must be an object")
        except Exception as exc:
            logger.exception("state_load_failed path=%s", self._state_file)
            if self._fail_closed:
                raise RuntimeError(f"Corrupted state file in fail-closed mode: {self._state_file}") from exc
            return None

        ver = payload.get("schema_version")
        if (self._fail_closed and ver != _SCHEMA_VERSION) or (not self._fail_closed and ver not in (None, 1, _SCHEMA_VERSION)):
            msg = f"Unsupported state schema_version: {ver!r}"
            if self._fail_closed:
                raise RuntimeError(msg)
            logger.warning(msg)
            return None

        stored_acc = str(payload.get("account_id", ""))
        if self._fail_closed and (not stored_acc or (expected_account_id and stored_acc != expected_account_id)):
            raise RuntimeError(f"State account mismatch: expected {expected_account_id!r}, got {stored_acc!r}")
        if expected_account_id and stored_acc and stored_acc != expected_account_id:
            logger.warning("State account mismatch: expected %r, got %r", expected_account_id, stored_acc)
            return None

        stored_fp = str(payload.get("config_fingerprint", ""))
        if expected_fingerprint and stored_fp != expected_fingerprint:
            if self._fail_closed: raise RuntimeError("State config_fingerprint mismatch in fail-closed mode")
            logger.warning("State config_fingerprint mismatch: expected %r, got %r; ignoring stale state", expected_fingerprint, stored_fp)
            return None
        if payload.get("kill_switch_active"):
            risk_manager._kill_switch_active = True
        if "strategy" in payload and hasattr(strategy, "load_state"):
            strategy.load_state(payload["strategy"])
        self.pending_order_id = str(payload.get("pending_order_id", ""))
        self.pending_client_order_id = str(payload.get("pending_client_order_id", ""))
        self.pending_order_fp = str(payload.get("pending_order_fp", ""))
        raw_pre = payload.get("pending_pre_lots")
        self.pending_pre_lots = int(raw_pre) if raw_pre is not None else None
        self.pending_since = float(payload.get("pending_since") or 0.0)
        self.last_rejected_fp = str(payload.get("last_rejected_fp", ""))
        self.reject_circuit_breaker = bool(payload.get("reject_circuit_breaker", False))
        self.last_bar_ts = str(payload.get("last_bar_ts", ""))
        self.config_fingerprint = stored_fp or expected_fingerprint
        if payload.get("last_target_weight") is not None:
            return TargetWeight(instrument_id=str(payload.get("instrument_id", "")), weight=Decimal(str(payload["last_target_weight"])), reason="restored_state")
        return None

    def save(self, strategy: Strategy, risk_manager: RiskManager, last_signal: TargetWeight | None, account_id: str = "") -> None:
        """Atomically persist kill-switch, strategy state, and last target signal."""
        if self._state_file is None: return
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "schema_version": _SCHEMA_VERSION,
            "account_id": account_id,
            "kill_switch_active": risk_manager.kill_switch_active,
            "last_target_weight": str(last_signal.weight) if last_signal else None,
            "instrument_id": last_signal.instrument_id if last_signal else "",
            "pending_order_id": self.pending_order_id,
            "pending_client_order_id": self.pending_client_order_id,
            "pending_order_fp": self.pending_order_fp,
            "pending_pre_lots": self.pending_pre_lots,
            "pending_since": self.pending_since,
            "last_rejected_fp": self.last_rejected_fp,
            "reject_circuit_breaker": self.reject_circuit_breaker,
            "last_bar_ts": self.last_bar_ts,
            "config_fingerprint": self.config_fingerprint,
        }
        if hasattr(strategy, "get_state"):
            payload["strategy"] = strategy.get_state()

        tmp = self._state_file.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2)); handle.flush(); os.fsync(handle.fileno())
        os.replace(tmp, self._state_file)

    def write_heartbeat(self) -> None:
        """Atomically update the heartbeat file with current UTC timestamp."""
        if self._heartbeat_file is None:
            return
        self._heartbeat_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._heartbeat_file.with_suffix(".tmp")
        tmp.write_text(datetime.now(timezone.utc).isoformat(), encoding="utf-8")
        os.replace(tmp, self._heartbeat_file)

    def acquire_lock(self) -> None:
        """Acquire exclusive OS advisory lock on lock file to prevent concurrent instances."""
        if self._lock_file is None or self._lock_fd is not None: return
        self._lock_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self._lock_file), os.O_CREAT | os.O_RDWR)
        try:
            if sys.platform == "win32":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.ftruncate(fd, 0); os.lseek(fd, 0, os.SEEK_SET); os.write(fd, str(os.getpid()).encode("ascii"))
            self._lock_fd = fd
        except OSError as exc:
            os.close(fd); raise RuntimeError(f"State lock already held: {self._lock_file}") from exc

    def release_lock(self) -> None:
        """Release exclusive OS advisory lock on shutdown."""
        if self._lock_fd is None: return
        fd, self._lock_fd = self._lock_fd, None
        try:
            if sys.platform == "win32":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET); msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def reconcile_pending_order(
    broker: Any, store: EngineStateStore, strategy: Strategy, risk_manager: RiskManager, active_signal: TargetWeight | None, account_id: str, fp: str = ""
) -> tuple[str, Any]:
    """Reconcile persisted pending order/client_order_id; returns (outcome, result).

    An order the broker does not know is UNKNOWN during a short grace period, because it may still arrive.
    After that it was never accepted: the pending record is dropped and the outcome is NONE. Callers must
    size the next order from a portfolio that they read after this call.
    """
    if not store.pending_order_id and not store.pending_client_order_id: return "NONE", None
    pending = broker.get_order_state(store.pending_order_id) if store.pending_order_id else None
    if pending is None and store.pending_client_order_id:
        pending = broker.get_order_state(store.pending_client_order_id, by_request_id=True)
    if pending is None:
        age = time.time() - store.pending_since
        if store.pending_since <= 0.0 or age < 0.0:
            store.pending_since, age = time.time(), 0.0
        if age < _NOT_FOUND_GRACE_SEC:
            store.save(strategy, risk_manager, active_signal, account_id)
            return "UNKNOWN", None
        logger.warning("pending_order_not_found client_order_id=%s age=%.0fs; treating as never accepted", store.pending_client_order_id, age)
        store.clear_pending()
        store.save(strategy, risk_manager, active_signal, account_id)
        return "NONE", None
    if pending.status.value == "UNKNOWN":
        store.reject_circuit_breaker = True
        store.save(strategy, risk_manager, active_signal, account_id)
        return "UNKNOWN", pending
    if pending.status.value in ("NEW", "PARTIALLY_FILLED"):
        store.pending_order_id = pending.order_id
        store.save(strategy, risk_manager, active_signal, account_id)
        return "ACTIVE", None
    rej_fp = store.pending_order_fp or fp
    store.clear_pending()
    if pending.status.value in ("CANCELLED", "REJECTED"):
        if pending.executed_lots > 0:
            store.save(strategy, risk_manager, active_signal, account_id); return "PARTIAL_TERMINAL", pending
        if rej_fp: store.last_rejected_fp = rej_fp
        if store._fail_closed: store.reject_circuit_breaker = True
        store.save(strategy, risk_manager, active_signal, account_id); return pending.status.value, pending
    store.save(strategy, risk_manager, active_signal, account_id); return "FILLED", pending

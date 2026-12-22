"""Risk management: leverage caps, daily loss kill-switch, schedule guard, and deadband."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from decimal import Decimal

from t_invest_bot.models import AccountState, TargetWeight
from t_invest_bot.schedule import is_exchange_open
from t_invest_bot.time_utils import to_exchange_time


@dataclass(frozen=True, slots=True)
class RiskConfig:
    """Risk guardrails and rebalancing thresholds."""

    max_leverage: Decimal = Decimal("1.0")
    max_daily_loss_pct: Decimal = Decimal("0.03")
    min_delta_weight: Decimal = Decimal("0.02")
    enforce_schedule: bool = True
    schedule_profile: str = "custom"  # "spb_crypto" | "moex_forts" | "custom"
    schedule_start_msk: time | None = None
    schedule_end_msk: time = time(23, 55)
    allowed_weekdays: tuple[int, ...] = (0, 1, 2, 3, 4)
    closed_dates: frozenset[date] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if self.max_leverage < Decimal("0"):
            raise ValueError("max_leverage must be >= 0")
        if self.max_daily_loss_pct <= Decimal("0") or self.max_daily_loss_pct > Decimal("1"):
            raise ValueError("max_daily_loss_pct must be in (0, 1]")
        if self.min_delta_weight < Decimal("0"):
            raise ValueError("min_delta_weight must be >= 0")


@dataclass(frozen=True, slots=True)
class RiskDecision:
    """Outcome of evaluating a strategy target weight against risk rules."""

    approved: bool
    target_weight: Decimal
    reason: str = ""
    kill_switch_triggered: bool = False


class RiskManager:
    """Validates and constrains strategy signals before order generation."""

    def __init__(self, config: RiskConfig | None = None) -> None:
        self.config = config or RiskConfig()
        self._kill_switch_active = False

    @property
    def kill_switch_active(self) -> bool:
        """Whether the daily loss kill-switch has been triggered."""
        return self._kill_switch_active

    def reset_kill_switch(self) -> None:
        """Manually reset the daily loss kill-switch (e.g., at start of new session)."""
        self._kill_switch_active = False

    def is_within_schedule(self, now: datetime | None = None, schedule_open_override: bool | None = None) -> bool:
        """Return True if `now` falls within configured MSK trading hours and weekdays."""
        if not self.config.enforce_schedule:
            return True
        if schedule_open_override is not None:
            return schedule_open_override
        msk_now = to_exchange_time(now or datetime.now(timezone.utc))
        return is_exchange_open(
            msk_now=msk_now,
            profile=self.config.schedule_profile,
            schedule_start=self.config.schedule_start_msk,
            schedule_end=self.config.schedule_end_msk,
            allowed_weekdays=self.config.allowed_weekdays,
            closed_dates=self.config.closed_dates,
        )

    def check_daily_loss(self, account: AccountState) -> RiskDecision | None:
        """Check daily loss kill-switch independently of strategy signals."""
        if self._is_daily_loss_breached(account):
            self._kill_switch_active = True
            return RiskDecision(
                approved=False,
                target_weight=Decimal("0"),
                reason="Daily loss kill-switch triggered",
                kill_switch_triggered=True,
            )
        return None

    def evaluate(self, signal: TargetWeight, account: AccountState, current_weight: Decimal, now: datetime | None = None, schedule_open_override: bool | None = None) -> RiskDecision:
        """Evaluate a TargetWeight signal against all risk guardrails."""
        if not signal.weight.is_finite() or not current_weight.is_finite():
            return RiskDecision(approved=False, target_weight=Decimal("0"), reason="Non-finite weight")
        kill = self.check_daily_loss(account)
        if kill is not None:
            return kill

        if not self.is_within_schedule(now, schedule_open_override=schedule_open_override):
            return RiskDecision(approved=False, target_weight=current_weight, reason="Outside configured MSK trading schedule")

        if account.equity <= Decimal("0"):
            return RiskDecision(approved=False, target_weight=current_weight, reason="Account has no equity")

        max_lev = self.config.max_leverage
        clamped = max(-max_lev, min(max_lev, signal.weight))
        if abs(clamped - current_weight) < self.config.min_delta_weight:
            return RiskDecision(
                approved=False,
                target_weight=current_weight,
                reason=f"Delta {abs(clamped - current_weight)} below min_delta_weight {self.config.min_delta_weight}",
            )
        return RiskDecision(approved=True, target_weight=clamped, reason="Approved")

    def _is_daily_loss_breached(self, account: AccountState) -> bool:
        if self._kill_switch_active:
            return True
        start_equity = account.equity - account.daily_pnl
        if account.equity <= Decimal("0"):
            # A never-funded account has nothing to lose; do not latch the kill-switch on it.
            return bool(account.positions) or start_equity > Decimal("0")
        base = start_equity if start_equity > Decimal("0") else account.equity
        return ((-account.daily_pnl) / base) >= self.config.max_daily_loss_pct

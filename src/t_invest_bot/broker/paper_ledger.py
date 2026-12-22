"""Cash, positions, fill accounting, and overnight carry ledger for PaperBroker."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from t_invest_bot.models import AccountState, InstrumentInfo, OrderSide, Position
from t_invest_bot.time_utils import to_exchange_time

_BPS_DIVISOR = Decimal("10000")


class PaperLedger:
    """Tracks cash, open positions, fills, and equity for paper trading."""

    def __init__(self, account_id: str, initial_cash: Decimal, currency: str) -> None:
        self.account_id = account_id
        self.cash = initial_cash
        self.start_of_day_equity = initial_cash
        self._sod_date: date | None = None
        self.currency = currency
        self.positions: dict[str, Position] = {}

    def apply_fill(
        self,
        instrument: InstrumentInfo,
        side: OrderSide,
        quantity_lots: int,
        fill_price: Decimal,
    ) -> None:
        """Update cash and position average price after a simulated fill."""
        signed_lots = quantity_lots if side == OrderSide.BUY else -quantity_lots
        signed_units = Decimal(signed_lots * instrument.lot)
        self.cash -= signed_units * fill_price

        existing = self.positions.get(instrument.uid)
        prev_lots = existing.quantity_lots if existing else 0
        new_lots = prev_lots + signed_lots
        if new_lots == 0:
            self.positions.pop(instrument.uid, None)
            return

        if prev_lots == 0 or (prev_lots > 0 and signed_lots > 0) or (prev_lots < 0 and signed_lots < 0):
            prev_abs, add_abs = abs(prev_lots), abs(signed_lots)
            prev_avg = existing.average_price if existing else Decimal("0")
            avg_price = (prev_avg * prev_abs + fill_price * add_abs) / Decimal(prev_abs + add_abs)
        elif abs(signed_lots) > abs(prev_lots):
            avg_price = fill_price
        else:
            avg_price = existing.average_price if existing else fill_price

        self.positions[instrument.uid] = Position(
            instrument_id=instrument.uid,
            ticker=existing.ticker if existing else instrument.ticker,
            quantity_lots=new_lots,
            average_price=avg_price,
            current_price=fill_price,
            unrealized_pnl=(fill_price - avg_price) * Decimal(new_lots * instrument.lot),
        )

    def apply_overnight_carry(
        self, days: int, carry_bps: Decimal, price_fn: object, lot_fn: object, instrument_id: str | None = None
    ) -> Decimal:
        """Deduct simulated overnight carry cost on open notional exposure."""
        if days <= 0 or carry_bps == Decimal("0"):
            return Decimal("0")
        total_cost = Decimal("0")
        for uid, pos in self.positions.items():
            if pos.quantity_lots == 0 or (instrument_id is not None and uid != instrument_id):
                continue
            price = price_fn(uid)  # type: ignore[operator]
            lot = lot_fn(uid)  # type: ignore[operator]
            notional = abs(Decimal(pos.quantity_lots * lot) * price)
            total_cost += notional * (carry_bps / _BPS_DIVISOR) * Decimal(days)
        self.cash -= total_cost
        return total_cost

    def account_state(self, price_fn: object, lot_fn: object, now: datetime | None = None) -> AccountState:
        """Compute current AccountState with mark-to-market positions."""
        updated: dict[str, Position] = {}
        positions_value = Decimal("0")
        for uid, pos in self.positions.items():
            if pos.quantity_lots == 0:
                continue
            price = price_fn(uid)  # type: ignore[operator]
            units = Decimal(pos.quantity_lots * lot_fn(uid))  # type: ignore[operator]
            positions_value += price * units
            updated[uid] = Position(
                instrument_id=uid,
                ticker=pos.ticker,
                quantity_lots=pos.quantity_lots,
                average_price=pos.average_price,
                current_price=price,
                unrealized_pnl=(price - pos.average_price) * units,
            )

        ts = now or datetime.now(timezone.utc)
        exchange_day = to_exchange_time(ts).date()
        self.positions = updated
        equity = self.cash + positions_value
        if self._sod_date is None:
            self._sod_date = exchange_day
        elif exchange_day > self._sod_date:
            self._sod_date = exchange_day
            self.start_of_day_equity = equity
        return AccountState(
            account_id=self.account_id,
            equity=equity,
            cash=self.cash,
            currency=self.currency,
            positions=dict(updated),
            daily_pnl=equity - self.start_of_day_equity,
            timestamp=ts,
        )

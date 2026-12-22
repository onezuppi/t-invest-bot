"""Conversion helpers between T-Investments SDK protobuf objects and domain models."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from t_invest_bot.models import InstrumentInfo, OrderStatus

_NANO_FACTOR = Decimal("1000000000")


def quotation_to_decimal(value: Any) -> Decimal:
    """Convert SDK Quotation or MoneyValue (units + nano) to Decimal."""
    if value is None:
        return Decimal("0")
    units = getattr(value, "units", 0) or 0
    nano = getattr(value, "nano", 0) or 0
    if not isinstance(units, (int, float)) or not isinstance(nano, (int, float)):
        return Decimal("0")
    return Decimal(units) + (Decimal(nano) / _NANO_FACTOR)


def decimal_to_quotation(value: Decimal, quotation_cls: Any) -> Any:
    """Convert Decimal into an SDK Quotation instance."""
    units = int(value)
    nano = int((value - Decimal(units)) * _NANO_FACTOR)
    return quotation_cls(units=units, nano=nano)


def map_instrument(inst: Any) -> InstrumentInfo:
    """Map an SDK Instrument message to InstrumentInfo."""
    return InstrumentInfo(
        uid=getattr(inst, "uid", "") or getattr(inst, "figi", ""),
        figi=getattr(inst, "figi", ""),
        ticker=getattr(inst, "ticker", ""),
        class_code=getattr(inst, "class_code", ""),
        name=getattr(inst, "name", ""),
        currency=str(getattr(inst, "currency", "rub")).upper(),
        lot=int(getattr(inst, "lot", 1) or 1),
        min_price_increment=quotation_to_decimal(getattr(inst, "min_price_increment", None)) or Decimal("0.01"),
        min_price_increment_amount=quotation_to_decimal(getattr(inst, "min_price_increment_amount", None)),
        instrument_type=str(getattr(inst, "instrument_type", "")),
        api_trade_available_flag=bool(getattr(inst, "api_trade_available_flag", True)),
        buy_available_flag=bool(getattr(inst, "buy_available_flag", True)),
        sell_available_flag=bool(getattr(inst, "sell_available_flag", True)),
        short_enabled_flag=bool(getattr(inst, "short_enabled_flag", True)),
        exchange=str(getattr(inst, "exchange", "") or ""),
    )


def map_execution_status(raw_status: Any) -> OrderStatus:
    """Map an SDK OrderExecutionReportStatus to OrderStatus."""
    name = str(getattr(raw_status, "name", raw_status)).upper()
    if "FILL" in name and "PARTIAL" not in name:
        return OrderStatus.FILLED
    if "PARTIAL" in name:
        return OrderStatus.PARTIALLY_FILLED
    if "CANCEL" in name:
        return OrderStatus.CANCELLED
    if "REJECT" in name:
        return OrderStatus.REJECTED
    if "NEW" in name:
        return OrderStatus.NEW
    return OrderStatus.UNKNOWN

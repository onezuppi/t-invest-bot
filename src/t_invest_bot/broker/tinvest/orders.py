"""Order submission, trading status checks, and open-order queries for TInvestBroker."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from t_invest_bot.broker.base import OrderNotSentError, PreSubmitBrokerError
from t_invest_bot.broker.tinvest.convert import decimal_to_quotation, map_execution_status, quotation_to_decimal
from t_invest_bot.broker.tinvest.limits import assert_max_lots, round_limit_price
from t_invest_bot.models import InstrumentInfo, OrderRequest, OrderResult, OrderSide, OrderType


def assert_tradable(client: Any, request: OrderRequest, info: InstrumentInfo, sandbox: bool = True) -> None:
    """Verify instrument flags and TradingStatus fail-closed."""
    if not info.api_trade_available_flag:
        raise PreSubmitBrokerError(f"API trading disabled for {request.instrument_id}")
    if request.side == OrderSide.BUY and not info.buy_available_flag:
        raise PreSubmitBrokerError(f"BUY disabled for {request.instrument_id}")
    if request.side == OrderSide.SELL and not info.sell_available_flag:
        raise PreSubmitBrokerError(f"SELL disabled for {request.instrument_id}")
    if not hasattr(client.market_data, "get_trading_status"):
        raise PreSubmitBrokerError("TradingStatus check requires get_trading_status support")
    st = client.market_data.get_trading_status(instrument_id=request.instrument_id)
    if getattr(st, "api_trade_available_flag", None) is not True:
        raise PreSubmitBrokerError(f"TradingStatus API trading disabled for {request.instrument_id}")
    if getattr(st, "only_best_price", False) is True:
        raise PreSubmitBrokerError(f"Only best-price orders are available for {request.instrument_id}")
    if request.order_type == OrderType.MARKET and getattr(st, "market_order_available_flag", None) is not True:
        raise PreSubmitBrokerError(f"Market orders disabled for {request.instrument_id}")
    if request.order_type == OrderType.LIMIT and getattr(st, "limit_order_available_flag", None) is not True:
        raise PreSubmitBrokerError(f"Limit orders disabled for {request.instrument_id}")
    raw_status = getattr(st, "trading_status", "")
    status_name = str(getattr(raw_status, "name", raw_status)).upper().removeprefix("SECURITY_TRADING_STATUS_")
    both = (OrderType.MARKET, OrderType.LIMIT)
    lim_only = (OrderType.LIMIT,)
    matrix = {
        "NORMAL_TRADING": both, "NORMAL": both, "SESSION_OPEN": both,
        "OPENING_AUCTION_PERIOD": both, "OPENING_PERIOD": both, "CLOSING_AUCTION": both,
        "TRADING_AT_CLOSING_AUCTION_PRICE": both, "CLOSING_PERIOD": both, "AUCTION": both,
        "DEALER_NORMAL_TRADING": lim_only, "SESSION_ASSIGNED": lim_only,
    }
    allowed_types = matrix.get(status_name)
    if allowed_types is None or request.order_type not in allowed_types:
        raise PreSubmitBrokerError(f"Instrument {request.instrument_id} trading_status={status_name!r} disallows {request.order_type.value}")


def submit_order(
    client: Any,
    sdk: Any,
    account_id: str,
    request: OrderRequest,
    info: InstrumentInfo,
    sandbox: bool,
    confirm_margin_trade: bool,
) -> OrderResult:
    """Validate the order, then submit it. Any failure before PostOrder raises PreSubmitBrokerError."""
    try:
        kwargs = _build_order_kwargs(client, sdk, account_id, request, info, sandbox, confirm_margin_trade)
    except PreSubmitBrokerError:
        raise
    except Exception as exc:
        raise OrderNotSentError(f"Order for {request.instrument_id} was not sent: {exc}") from exc

    resp = client.orders.post_order(**kwargs)
    exec_raw = getattr(resp, "executed_order_price", None)
    return OrderResult(
        order_id=getattr(resp, "order_id", kwargs["order_id"]),
        instrument_id=request.instrument_id,
        side=request.side,
        requested_lots=request.quantity_lots,
        executed_lots=int(getattr(resp, "lots_executed", 0)),
        executed_price=quotation_to_decimal(exec_raw) if exec_raw is not None else None,
        status=map_execution_status(getattr(resp, "execution_report_status", None)),
        message=str(getattr(resp, "message", "")),
    )


def _build_order_kwargs(
    client: Any, sdk: Any, account_id: str, request: OrderRequest, info: InstrumentInfo, sandbox: bool, confirm_margin_trade: bool
) -> dict[str, Any]:
    """Check trading status and limits, and return PostOrder arguments."""
    if not sandbox and info.instrument_type == "futures" and not confirm_margin_trade:
        raise PreSubmitBrokerError("Live futures orders require confirm_margin_trade=True")

    assert_tradable(client, request, info, sandbox=sandbox)
    order_id = request.client_order_id or str(uuid.uuid4())
    kwargs: dict[str, Any] = {
        "account_id": account_id,
        "instrument_id": request.instrument_id,
        "quantity": request.quantity_lots,
        "direction": sdk.OrderDirection.ORDER_DIRECTION_BUY if request.side == OrderSide.BUY else sdk.OrderDirection.ORDER_DIRECTION_SELL,
        "order_type": sdk.OrderType.ORDER_TYPE_MARKET if request.order_type == OrderType.MARKET else sdk.OrderType.ORDER_TYPE_LIMIT,
        "order_id": order_id,
    }
    if confirm_margin_trade:
        kwargs["confirm_margin_trade"] = True
    if info.instrument_type == "futures" and hasattr(sdk, "PriceType"):
        kwargs["price_type"] = sdk.PriceType.PRICE_TYPE_POINT
    if request.limit_price is not None:
        px = round_limit_price(request.limit_price, request.side, info.min_price_increment)
        kwargs["price"] = decimal_to_quotation(px, sdk.Quotation)
    assert_max_lots(client, sdk, account_id, request, price_quotation=kwargs.get("price"), confirm_margin_trade=confirm_margin_trade)
    return kwargs

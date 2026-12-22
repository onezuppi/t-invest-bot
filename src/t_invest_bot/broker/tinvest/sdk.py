"""SDK dynamic loader and client opening helpers for T-Investments."""

from __future__ import annotations

import contextvars
import importlib
import time
from contextlib import AbstractContextManager, contextmanager
from typing import Any, Callable, Iterator

from t_invest_bot.broker.base import BrokerError


class MissingSDKError(BrokerError):
    """Raised when t-tech-investments SDK is not installed."""


def load_sdk() -> tuple[Any, Any]:
    """Import t_tech.invest (or legacy tinkoff.invest), raising MissingSDKError if absent."""
    for module_name in ("t_tech.invest", "tinkoff.invest"):
        try:
            sdk = importlib.import_module(module_name)
            sandbox_mod = importlib.import_module(f"{module_name}.sandbox.client")
            return sdk, sandbox_mod
        except ImportError:
            continue
    raise MissingSDKError(
        "Official T-Investments SDK ('t-tech-investments') is not installed. "
        "Install it with: pip install t-tech-investments "
        "--index-url https://opensource.tbank.ru/api/v4/projects/238/packages/pypi/simple"
    )


# Generous per-RPC deadlines for cross-region VPS <-> T-Bank WAN spikes while keeping calls bounded.
_METHOD_DEADLINES = {
    "PostOrder": 5.0,
    "CancelOrder": 5.0,
    "CancelStopOrder": 5.0,
    "GetOrderState": 3.0,
    "GetPortfolio": 5.0,
    "GetPositions": 5.0,
    "GetFuturesMargin": 5.0,
    "GetMaxLots": 3.0,
    "GetCandles": 5.0,
    "GetOrderBook": 3.0,
    "GetTradingStatus": 3.0,
}


_RPC_DEADLINE: contextvars.ContextVar[float | None] = contextvars.ContextVar("tinvest_rpc_deadline", default=None)


@contextmanager
def rpc_deadline_budget(deadline_monotonic: float | None) -> Iterator[None]:
    """Clamp nested gRPC call deadlines to the remaining monotonic wall-clock budget."""
    cur = _RPC_DEADLINE.get()
    eff = min(cur, deadline_monotonic) if (cur is not None and deadline_monotonic is not None) else (deadline_monotonic if deadline_monotonic is not None else cur)
    token = _RPC_DEADLINE.set(eff)
    try:
        yield
    finally:
        _RPC_DEADLINE.reset(token)


def _deadline_for_method(method: str) -> float:
    for name, sec in _METHOD_DEADLINES.items():
        if name in method:
            return sec
    return 5.0


def _build_deadline_interceptor() -> Any:
    try:
        import grpc
    except ImportError:
        return None

    class _DeadlineInterceptor(grpc.UnaryUnaryClientInterceptor):
        def intercept_unary_unary(self, continuation: Any, client_call_details: Any, request: Any) -> Any:
            timeout = client_call_details.timeout
            if timeout is None:
                timeout = _deadline_for_method(str(client_call_details.method))
            budget = _RPC_DEADLINE.get()
            if budget is not None:
                timeout = max(0.05, min(timeout, budget - time.monotonic()))
            if timeout != client_call_details.timeout:
                client_call_details = client_call_details._replace(timeout=timeout)
            return continuation(client_call_details, request)

    return _DeadlineInterceptor()


def open_client(
    token: str,
    sandbox: bool,
    sdk: Any,
    sandbox_mod: Any,
    client_factory: Callable[[], AbstractContextManager[Any]] | None = None,
) -> AbstractContextManager[Any]:
    """Open a gRPC client context manager with per-method deadlines for sandbox or live mode."""
    if client_factory is not None:
        return client_factory()
    interceptor = _build_deadline_interceptor()
    kw = {"interceptors": [interceptor]} if interceptor is not None else {}
    cls = sandbox_mod.SandboxClient if sandbox else sdk.Client
    try:
        return cls(token, **kw)
    except TypeError:
        return cls(token)

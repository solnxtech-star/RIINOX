"""
Per-request memo: answers that can't change during one request (e.g. "may this member see
costs?") are computed once instead of once per row of a list.

It is active only inside a request (RequestMemoMiddleware); background jobs, scripts and
services called directly always compute fresh. Anything that changes roles or memberships
clears it (signals in users.apps), so a change made earlier in the same request is seen.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any
from typing import Callable

_memo: ContextVar[dict | None] = ContextVar("riinox_request_memo", default=None)
_MISSING = object()


def memoised(key: tuple, compute: Callable[[], Any]) -> Any:
    store = _memo.get()
    if store is None:
        return compute()
    value = store.get(key, _MISSING)
    if value is _MISSING:
        value = compute()
        store[key] = value
    return value


def clear() -> None:
    store = _memo.get()
    if store is not None:
        store.clear()


class RequestMemoMiddleware:
    """Gives each request its own empty memo and throws it away afterwards."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _memo.set({})
        try:
            return self.get_response(request)
        finally:
            _memo.reset(token)

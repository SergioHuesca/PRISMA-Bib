"""#499: the request cap of one STANDARD search call, and the stop it shares with the weekly quota.

Every HTTP response counts toward the cap, a retried request's included (``httpx`` response
hook), and the cap is checked before each logical request. A request that starts under the cap may
be retried up to :attr:`~prismabib.sources.scopus.ScopusClient.MAX_ATTEMPTS` times, so a call can
overshoot its cap by at most 4 (spec #490, Decision 11).
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import ParamSpec, TypeGuard, TypeVar

import httpx

from prismabib.errors import ConfigError, QuotaExceededError

_P = ParamSpec("_P")
_R = TypeVar("_R")


class RequestCapReachedError(QuotaExceededError):
    """The call's request cap was reached before its next request; nothing was lost."""


class SearchStoppedError(QuotaExceededError):
    """A STANDARD search or dry run stopped by the cap or the weekly quota.

    Its message says what was kept and that the search can resume, so the CLI does not add the
    generic quota hint (which would be wrong for a dry run or a stop while counting).
    """


class RequestBudget:
    """The responses of one call, and its optional cap (``None``: no cap)."""

    def __init__(self, cap: int | None = None) -> None:
        self.cap = cap
        self.used = 0

    def __call__(self, _response: httpx.Response) -> None:
        self.used += 1

    def check(self) -> None:
        """Raise before a request that would start at or over the cap."""
        if self.cap is not None and self.used >= self.cap:
            raise RequestCapReachedError(f"request cap of {self.cap:,} reached")

    def guard(self, call: Callable[_P, _R]) -> Callable[_P, _R]:
        """``call``, preceded by :meth:`check`."""

        @functools.wraps(call)
        def guarded(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            self.check()
            return call(*args, **kwargs)

        return guarded

    def stopped(self, exc: QuotaExceededError, consequence: str) -> SearchStoppedError:
        """The stop to report for ``exc``: what stopped the call, the requests used, ``consequence``."""
        cause = (
            f"the request cap of {self.cap:,}"
            if isinstance(exc, RequestCapReachedError)
            else "the weekly Scopus quota"
        )
        return SearchStoppedError(
            f"The search call was stopped by {cause} after {self.used:,} request(s); every HTTP "
            f"response counts, retries included. {consequence}"
        )


def is_stop(exc: BaseException) -> TypeGuard[QuotaExceededError]:
    """Whether ``exc`` is a raw cap or quota stop that still needs its message."""
    return isinstance(exc, QuotaExceededError) and not isinstance(exc, SearchStoppedError)


def refuse_cap_on_complete(cap: int | None, view: str) -> None:
    """A cap belongs to the STANDARD view; the COMPLETE search keeps its options.

    Raises:
        ConfigError: If ``cap`` is given and the project's Search view is COMPLETE.
    """
    if cap is not None and view != "STANDARD":
        raise ConfigError(
            "--scopus-budget caps a STANDARD search, which counts and reads by offset; this "
            f"project's Search view is {view}, whose search reads by cursor and keeps its "
            "current options. Nothing was requested."
        )

"""Thin, rate-limited, error-mapped wrapper around the official kiteconnect SDK.
Reads are retried (idempotent). Order placement is NEVER retried: a network failure raises UncertainOrder and the
caller must reconcile via the order book."""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional

from kiteconnect import KiteConnect
from kiteconnect import exceptions as kex

from ..base import BrokerError, OrderRejected, RateLimited, SessionExpired, UncertainOrder


class RateLimiter:
    """Token bucket. Kite allows ~10 req/s overall; we stay below it."""

    def __init__(self, per_sec: float = 8.0):
        self.per_sec, self._next, self._lock = per_sec, 0.0, threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            self._next = max(self._next, now) + 1.0 / self.per_sec
            delay = self._next - 1.0 / self.per_sec - now
        if delay > 0:
            time.sleep(delay)


class ZerodhaClient:
    def __init__(self, api_key: str, access_token: str, kite: Optional[KiteConnect] = None,
                 limiter: Optional[RateLimiter] = None, on_session_expired: Optional[Callable[[], None]] = None):
        self.kite = kite or KiteConnect(api_key=api_key)
        if access_token:
            self.kite.set_access_token(access_token)
        self.limiter = limiter or RateLimiter()
        self.on_session_expired = on_session_expired

    def read(self, fn_name: str, *a: Any, retries: int = 2, **kw: Any) -> Any:
        last: Exception | None = None
        for attempt in range(retries + 1):
            self.limiter.wait()
            try:
                return getattr(self.kite, fn_name)(*a, **kw)
            except kex.TokenException as e:
                self._expired(); raise SessionExpired(str(e)) from e
            except kex.NetworkException as e:
                last = e; time.sleep(0.4 * (attempt + 1))
            except kex.GeneralException as e:
                if "Too many requests" in str(e):
                    last = RateLimited(str(e)); time.sleep(1.0 * (attempt + 1))
                else:
                    raise BrokerError(str(e)) from e
            except (kex.InputException, kex.PermissionException, kex.DataException) as e:
                raise BrokerError(str(e)) from e
            except Exception as e:                       # timeouts / connection resets from requests
                last = e; time.sleep(0.4 * (attempt + 1))
        raise BrokerError(f"{fn_name} failed after retries: {last}")

    def write(self, fn_name: str, *a: Any, **kw: Any) -> Any:
        """State-changing call. No retry. Outcome unknown on transport failure."""
        self.limiter.wait()
        try:
            return getattr(self.kite, fn_name)(*a, **kw)
        except kex.TokenException as e:
            self._expired(); raise SessionExpired(str(e)) from e
        except (kex.InputException, kex.OrderException, kex.PermissionException) as e:
            raise OrderRejected(str(e)) from e
        except kex.GeneralException as e:
            if "Too many requests" in str(e):
                raise RateLimited(str(e)) from e
            raise UncertainOrder(str(e)) from e
        except Exception as e:                           # NetworkException, timeouts, resets
            raise UncertainOrder(f"{fn_name}: outcome unknown ({e})") from e

    def _expired(self) -> None:
        if self.on_session_expired:
            self.on_session_expired()

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..trading.types import Quote

TERMINAL = {"COMPLETE", "CANCELLED", "REJECTED"}


class BrokerError(Exception): ...
class SessionExpired(BrokerError): ...
class RateLimited(BrokerError): ...
class OrderRejected(BrokerError): ...
class UncertainOrder(BrokerError):
    """The request may or may not have reached the broker (timeout / network). NEVER retry blindly;
    reconcile through the order book using the idempotency tag."""


@dataclass
class OrderRequest:
    symbol: str
    side: str                  # BUY / SELL
    qty: int
    order_type: str = "LIMIT"  # MARKET / LIMIT / SL / SL-M
    price: Optional[float] = None
    trigger_price: Optional[float] = None
    product: str = "MIS"       # intraday only
    tag: str = ""              # idempotency key (<= 20 alphanumeric chars for Kite)
    short_open: bool = False   # True only for a deliberate short-sale entry (paper-only); a stray SELL never opens a short


@dataclass
class BrokerOrder:
    order_id: str
    symbol: str
    side: str
    qty: int
    status: str                # OPEN / TRIGGER PENDING / COMPLETE / CANCELLED / REJECTED
    filled_qty: int = 0
    avg_price: float = 0.0
    tag: str = ""
    order_type: str = "LIMIT"
    price: Optional[float] = None
    trigger_price: Optional[float] = None
    message: str = ""
    ts: Optional[datetime] = None

    @property
    def terminal(self) -> bool:
        return self.status in TERMINAL


@dataclass
class BrokerPosition:
    symbol: str
    qty: int                   # net quantity (positive long)
    avg_price: float
    last_price: float = 0.0
    product: str = "MIS"
    pnl: float = 0.0


class Broker(ABC):
    name = "abstract"
    is_live = False

    @abstractmethod
    def profile(self) -> Dict[str, Any]: ...
    @abstractmethod
    def funds(self) -> float: ...
    @abstractmethod
    def quote(self, symbols: List[str]) -> Dict[str, Quote]: ...
    @abstractmethod
    def place_order(self, req: OrderRequest) -> str: ...
    @abstractmethod
    def modify_order(self, order_id: str, price: Optional[float] = None, trigger_price: Optional[float] = None,
                     qty: Optional[int] = None) -> str: ...
    @abstractmethod
    def cancel_order(self, order_id: str) -> None: ...
    @abstractmethod
    def get_order(self, order_id: str) -> BrokerOrder: ...
    @abstractmethod
    def orders(self) -> List[BrokerOrder]: ...
    @abstractmethod
    def trades(self) -> List[Dict[str, Any]]: ...
    @abstractmethod
    def positions(self) -> List[BrokerPosition]: ...
    @abstractmethod
    def holdings(self) -> List[Dict[str, Any]]: ...

    def find_by_tag(self, tag: str) -> Optional[BrokerOrder]:
        for o in self.orders():
            if o.tag == tag:
                return o
        return None

    # ---- protection: the broker-side stop (and target) that guards an open intraday position ----
    # Adapters with a native one-cancels-other order (Groww OCO) override these. The defaults degrade to a plain stop-loss order.
    def place_protection(self, symbol: str, side: str, qty: int, stop: float, target: Optional[float] = None, tag: str = "") -> str:
        """`side` is the EXIT side (SELL protects a long, BUY protects a short). Returns an id usable with the methods below."""
        buf = 1.005 if side == "BUY" else 0.995
        return self.place_order(OrderRequest(symbol, side, qty, "SL", price=round(stop * buf, 2), trigger_price=round(stop, 2), tag=tag))

    def modify_protection(self, pid: str, stop: Optional[float] = None, target: Optional[float] = None, side: str = "SELL") -> str:
        """Move the stop. Returns the id to use from now on (it changes if an adapter has to cancel and recreate)."""
        buf = 1.005 if side == "BUY" else 0.995
        return self.modify_order(pid, price=round(stop * buf, 2) if stop else None, trigger_price=stop)

    def cancel_protection(self, pid: str) -> None:
        self.cancel_order(pid)

    def get_protection(self, pid: str) -> BrokerOrder:
        return self.get_order(pid)

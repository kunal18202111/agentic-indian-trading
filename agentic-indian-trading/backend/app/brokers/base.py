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

"""Order placement/modification/cancellation/status through Kite. Intraday MIS equity only."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..base import BrokerOrder, OrderRejected, OrderRequest
from .zerodha_client import ZerodhaClient

_STATUS = {"COMPLETE": "COMPLETE", "REJECTED": "REJECTED", "CANCELLED": "CANCELLED", "OPEN": "OPEN",
           "TRIGGER PENDING": "TRIGGER PENDING", "VALIDATION PENDING": "OPEN", "PUT ORDER REQ RECEIVED": "OPEN",
           "MODIFY PENDING": "OPEN", "MODIFY VALIDATION PENDING": "OPEN", "CANCEL PENDING": "OPEN",
           "AMO REQ RECEIVED": "OPEN"}


def clean_tag(tag: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", tag)[:20]       # Kite: alphanumeric, max 20


def to_order(r: Dict[str, Any]) -> BrokerOrder:
    ts = r.get("order_timestamp")
    return BrokerOrder(order_id=str(r["order_id"]), symbol=r["tradingsymbol"], side=r["transaction_type"],
                       qty=int(r["quantity"]), status=_STATUS.get(r["status"], "OPEN"),
                       filled_qty=int(r.get("filled_quantity") or 0), avg_price=float(r.get("average_price") or 0),
                       tag=r.get("tag") or "", order_type=r.get("order_type", ""),
                       price=r.get("price") or None, trigger_price=r.get("trigger_price") or None,
                       message=r.get("status_message") or "", ts=ts if isinstance(ts, datetime) else None)


class ZerodhaOrders:
    def __init__(self, client: ZerodhaClient):
        self.c = client

    def place(self, req: OrderRequest) -> str:
        if req.product != "MIS":
            raise OrderRejected("only MIS (intraday) is allowed")
        k = self.c.kite
        params = dict(variety=k.VARIETY_REGULAR, exchange=k.EXCHANGE_NSE, tradingsymbol=req.symbol,
                      transaction_type=req.side, quantity=req.qty, product=k.PRODUCT_MIS,
                      order_type={"MARKET": k.ORDER_TYPE_MARKET, "LIMIT": k.ORDER_TYPE_LIMIT, "SL": k.ORDER_TYPE_SL,
                                  "SL-M": k.ORDER_TYPE_SLM}[req.order_type],
                      validity=k.VALIDITY_DAY, tag=clean_tag(req.tag) or None)
        if req.price is not None:
            params["price"] = req.price
        if req.trigger_price is not None:
            params["trigger_price"] = req.trigger_price
        return str(self.c.write("place_order", **params))

    def modify(self, order_id: str, price: Optional[float], trigger_price: Optional[float], qty: Optional[int]) -> str:
        kw: Dict[str, Any] = {}
        if price is not None: kw["price"] = price
        if trigger_price is not None: kw["trigger_price"] = trigger_price
        if qty is not None: kw["quantity"] = qty
        return str(self.c.write("modify_order", variety=self.c.kite.VARIETY_REGULAR, order_id=order_id, **kw))

    def cancel(self, order_id: str) -> None:
        self.c.write("cancel_order", variety=self.c.kite.VARIETY_REGULAR, order_id=order_id)

    def all(self) -> List[BrokerOrder]:
        return [to_order(r) for r in self.c.read("orders")]

    def get(self, order_id: str) -> BrokerOrder:
        hist = self.c.read("order_history", order_id)
        if not hist:
            raise OrderRejected(f"order {order_id} not found")
        return to_order(hist[-1])

    def trades(self) -> List[Dict[str, Any]]:
        return self.c.read("trades")

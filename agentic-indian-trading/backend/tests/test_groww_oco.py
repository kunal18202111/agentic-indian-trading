"""Groww OCO protection against a recording fake of the SDK: request shape, trailing via modify, cancel-and-recreate fallback,
and fill resolution from the order book. Response field names are UNVERIFIED against the live API (see broker docstring)."""
from types import SimpleNamespace

import pytest

from app.brokers.base import BrokerOrder, OrderRejected
from app.brokers.groww.broker import GrowwBroker


class FakeG:
    SMART_ORDER_TYPE_OCO, SEGMENT_CASH, PRODUCT_MIS, EXCHANGE_NSE, VALIDITY_DAY = "OCO", "CASH", "MIS", "NSE", "DAY"
    TRANSACTION_TYPE_BUY, TRANSACTION_TYPE_SELL, ORDER_TYPE_STOP_LOSS, ORDER_TYPE_LIMIT = "BUY", "SELL", "STOP_LOSS", "LIMIT"

    def __init__(self):
        self.calls, self.state, self.fail_modify = [], "ACTIVE", False

    def create_smart_order(self, **kw): self.calls.append(("create", kw)); return {"smart_order_id": f"abc{len(self.calls)}"}
    def modify_smart_order(self, **kw):
        self.calls.append(("modify", kw))
        if self.fail_modify:
            raise RuntimeError("boom")
        return {}
    def cancel_smart_order(self, **kw): self.calls.append(("cancel", kw)); return {}
    def get_smart_order(self, **kw):
        return {"status": self.state, "trading_symbol": "TCS", "transaction_type": "SELL", "quantity": 10, "target": {"trigger_price": "110.00"}}


def broker(g):
    class C:
        def __init__(self): self.g = g
        def read(self, fn, *a, **kw): return getattr(g, fn)(*a, **kw)
        def write(self, fn, **kw):
            try: return getattr(g, fn)(**kw)
            except RuntimeError as e: raise OrderRejected(str(e))
    return GrowwBroker(C())


def test_oco_request_shape_for_a_long_and_a_short():
    g = FakeG(); b = broker(g)
    pid = b.place_protection("TCS", "SELL", 10, 95.0, 110.0, tag="k1")
    kind, kw = g.calls[-1]
    assert pid.startswith("oco_") and kind == "create" and kw["smart_order_type"] == "OCO" and kw["product_type"] == "MIS"
    assert kw["net_position_quantity"] == 10 and kw["transaction_type"] == "SELL"
    assert kw["stop_loss"]["trigger_price"] == "95.00" and kw["target"]["trigger_price"] == "110.00"
    b.place_protection("TCS", "BUY", 10, 105.0, 90.0)
    assert g.calls[-1][1]["net_position_quantity"] == -10 and g.calls[-1][1]["transaction_type"] == "BUY"


def test_trailing_modifies_in_place_and_falls_back_to_cancel_and_recreate():
    g = FakeG(); b = broker(g)
    pid = b.place_protection("TCS", "SELL", 10, 95.0, 110.0)
    assert b.modify_protection(pid, stop=98.0, target=110.0) == pid and g.calls[-1][0] == "modify"
    g.fail_modify = True
    new = b.modify_protection(pid, stop=99.0, target=110.0)
    kinds = [c[0] for c in g.calls]
    assert kinds[-2:] == ["cancel", "create"] and new.startswith("oco_") and g.calls[-1][1]["stop_loss"]["trigger_price"] == "99.00"


def test_a_triggered_oco_is_not_recreated_and_fill_comes_from_the_order_book():
    g = FakeG(); b = broker(g)
    pid = b.place_protection("TCS", "SELL", 10, 95.0, 110.0)
    g.state, g.fail_modify = "TRIGGERED", True
    with pytest.raises(OrderRejected):
        b.modify_protection(pid, stop=99.0, target=110.0)             # already firing: do not stack a second order
    b.orders = lambda: [BrokerOrder("o1", "TCS", "SELL", 10, "COMPLETE", filled_qty=10, avg_price=94.8)]
    assert b.get_protection(pid).status == "OPEN"                      # TRIGGERED is not yet a fill
    g.state = "COMPLETED"
    p = b.get_protection(pid)
    assert p.status == "COMPLETE" and p.filled_qty == 10 and abs(p.avg_price - 94.8) < 1e-9
    g.state = "CANCELLED"
    assert b.get_protection(pid).status == "CANCELLED"

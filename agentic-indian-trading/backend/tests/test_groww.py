import pytest

from app.brokers.base import OrderRejected, OrderRequest, UncertainOrder
from app.brokers.groww.broker import GrowwBroker, GrowwClient, clean_tag, to_order


class Boom(Exception): ...


class FakeG:
    SEGMENT_CASH, EXCHANGE_NSE, VALIDITY_DAY, PRODUCT_MIS = "CASH", "NSE", "DAY", "MIS"
    ORDER_TYPE_LIMIT, ORDER_TYPE_MARKET, ORDER_TYPE_STOP_LOSS, ORDER_TYPE_STOP_LOSS_MARKET = "LIMIT", "MARKET", "SL", "SL_M"
    TRANSACTION_TYPE_BUY, TRANSACTION_TYPE_SELL = "BUY", "SELL"

    def __init__(self, fail=None):
        self.placed, self.fail = [], fail

    def place_order(self, **kw):
        if self.fail:
            raise self.fail
        self.placed.append(kw)
        return {"groww_order_id": "GMK1", "order_status": "NEW"}

    def get_user_profile(self):
        return {"vendor_user_id": "u", "nse_enabled": False, "active_segments": ["FNO"]}

    def get_order_list(self, **kw):
        return {"order_list": [{"groww_order_id": "GMK1", "trading_symbol": "INFY", "transaction_type": "BUY", "quantity": 5,
                                "filled_quantity": 5, "average_fill_price": 1250.5, "order_status": "EXECUTED",
                                "order_reference_id": clean_tag("abc123def456abc123def456abc123def456abcd")}]}


def broker(g):
    return GrowwBroker(GrowwClient(g, per_sec=1000))


def test_place_order_is_intraday_and_tagged():
    g = FakeG()
    oid = broker(g).place_order(OrderRequest("INFY", "BUY", 5, "LIMIT", price=1250, tag="abc-123"))
    kw = g.placed[0]
    assert oid == "GMK1" and kw["product"] == "MIS" and kw["transaction_type"] == "BUY"
    assert len(kw["order_reference_id"]) >= 8


def test_delivery_product_refused():
    with pytest.raises(OrderRejected):
        broker(FakeG()).place_order(OrderRequest("INFY", "BUY", 1, product="CNC"))


def test_transport_failure_is_uncertain_never_retried():
    g = FakeG(fail=Boom("timeout"))
    with pytest.raises(UncertainOrder):
        broker(g).place_order(OrderRequest("INFY", "BUY", 1, "MARKET"))
    assert g.placed == []


def test_find_by_tag_and_status_mapping():
    b = broker(FakeG())
    o = b.find_by_tag("abc123def456abc123def456abc123def456abcd")
    assert o and o.status == "COMPLETE" and o.filled_qty == 5 and o.avg_price == 1250.5
    assert to_order({"groww_order_id": "x", "order_status": "TRIGGER_PENDING", "quantity": 1}).status == "TRIGGER PENDING"


def test_equity_not_ready_reports_reasons():
    why = broker(FakeG()).equity_ready()
    assert any("NSE" in w for w in why) and any("cash-equity" in w for w in why)

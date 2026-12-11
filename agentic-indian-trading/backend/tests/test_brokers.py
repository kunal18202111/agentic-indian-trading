from datetime import datetime
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
from kiteconnect import exceptions as kex

from app.brokers.base import OrderRejected, OrderRequest, SessionExpired, UncertainOrder
from app.brokers.paper import PaperBroker
from app.brokers.zerodha.zerodha_auth import TokenStore, token_expiry
from app.brokers.zerodha.zerodha_client import RateLimiter, ZerodhaClient
from app.brokers.zerodha.zerodha_orders import ZerodhaOrders, clean_tag, to_order
from app.trading import costs
from app.trading.types import Quote

IST = ZoneInfo("Asia/Kolkata")


def feed(prices):
    return lambda syms: {s: Quote(s, prices[s], datetime.now(IST), source="test") for s in syms if s in prices}


def test_costs_buy_vs_sell():
    assert costs.charges("SELL", 100, 500) > costs.charges("BUY", 100, 500) * 0.5
    assert costs.charges("BUY", 1, 100) > 0
    assert costs.round_trip(100, 500, 505) < 100


def test_paper_buy_sell_roundtrip_and_pnl():
    px = {"TCS": 100.0}
    b = PaperBroker(feed(px), capital=50_000, slippage_pct=0)
    oid = b.place_order(OrderRequest("TCS", "BUY", 100, "LIMIT", price=101, tag="a1"))
    assert b.get_order(oid).status == "COMPLETE"
    assert b.positions()[0].qty == 100
    px["TCS"] = 105.0
    b.place_order(OrderRequest("TCS", "SELL", 100, "LIMIT", price=104, tag="a2"))
    assert not b.positions()
    assert b.realized == pytest.approx(500 - b.charges_paid, rel=1e-6)


def test_paper_idempotent_tag():
    b = PaperBroker(feed({"X": 10.0}), capital=10_000)
    a = b.place_order(OrderRequest("X", "BUY", 10, "LIMIT", price=11, tag="same"))
    c = b.place_order(OrderRequest("X", "BUY", 10, "LIMIT", price=11, tag="same"))
    assert a == c and len(b.orders()) == 1


def test_paper_rejects_no_funds_no_short_no_cnc():
    b = PaperBroker(feed({"X": 100.0}), capital=1_000)
    assert b.get_order(b.place_order(OrderRequest("X", "BUY", 100, "LIMIT", price=101))).status == "REJECTED"
    assert b.get_order(b.place_order(OrderRequest("X", "SELL", 1, "LIMIT", price=99))).status == "REJECTED"
    with pytest.raises(OrderRejected):
        b.place_order(OrderRequest("X", "BUY", 1, "LIMIT", price=101, product="CNC"))


def test_paper_partial_fill_and_stop_trigger():
    px = {"X": 100.0}
    b = PaperBroker(feed(px), capital=100_000, slippage_pct=0, max_fill_qty=40)
    oid = b.place_order(OrderRequest("X", "BUY", 100, "LIMIT", price=101))
    o = b.get_order(oid)
    assert o.filled_qty == 40 and o.status == "OPEN"
    b.process(); b.process()
    assert b.get_order(oid).status == "COMPLETE" and b.get_order(oid).filled_qty == 100
    b2 = PaperBroker(feed(px), capital=100_000, slippage_pct=0)
    b2.place_order(OrderRequest("X", "BUY", 10, "LIMIT", price=101))
    sl = b2.place_order(OrderRequest("X", "SELL", 10, "SL", price=94, trigger_price=95))
    assert b2.get_order(sl).status == "TRIGGER PENDING"
    px["X"] = 94.5
    b2.process()
    assert b2.get_order(sl).status == "COMPLETE"


def test_token_store_perms_and_expiry(tmp_path):
    st = TokenStore(str(tmp_path))
    issued = datetime(2026, 12, 2, 8, 0, tzinfo=IST)
    st.save("tok", "U1", now=issued)
    assert oct(st.path.stat().st_mode & 0o777) == "0o600"
    assert st.load(now=datetime(2026, 12, 2, 20, 0, tzinfo=IST)) == "tok"
    assert st.load(now=datetime(2026, 12, 3, 6, 1, tzinfo=IST)) is None
    assert token_expiry(datetime(2026, 12, 2, 3, 0, tzinfo=IST)).hour == 6


def make_client(kite):
    return ZerodhaClient("k", "t", kite=kite, limiter=RateLimiter(1000))


def test_client_read_retries_then_succeeds():
    kite = MagicMock(); kite.profile.side_effect = [kex.NetworkException("x"), {"user_id": "AB1"}]
    assert make_client(kite).read("profile")["user_id"] == "AB1"


def test_client_token_exception_maps_and_notifies():
    kite = MagicMock(); kite.profile.side_effect = kex.TokenException("expired")
    called = []
    c = ZerodhaClient("k", "t", kite=kite, limiter=RateLimiter(1000), on_session_expired=lambda: called.append(1))
    with pytest.raises(SessionExpired):
        c.read("profile")
    assert called


def test_client_order_network_failure_is_uncertain_and_not_retried():
    kite = MagicMock(); kite.place_order.side_effect = kex.NetworkException("timeout")
    with pytest.raises(UncertainOrder):
        make_client(kite).write("place_order", variety="regular")
    assert kite.place_order.call_count == 1


def test_client_order_rejection_maps():
    kite = MagicMock(); kite.place_order.side_effect = kex.OrderException("no margin")
    with pytest.raises(OrderRejected):
        make_client(kite).write("place_order")


def test_zerodha_orders_builds_mis_request_and_blocks_cnc():
    from kiteconnect import KiteConnect
    kite = MagicMock()
    for k, v in vars(KiteConnect).items():
        if k.isupper():
            setattr(kite, k, v)
    kite.place_order.return_value = "2201"
    o = ZerodhaOrders(make_client(kite))
    assert o.place(OrderRequest("TCS", "BUY", 5, "LIMIT", price=100.0, tag="ab-12_cd")) == "2201"
    kw = kite.place_order.call_args.kwargs
    assert kw["product"] == "MIS" and kw["tag"] == "ab12cd" and kw["tradingsymbol"] == "TCS"
    with pytest.raises(OrderRejected):
        o.place(OrderRequest("TCS", "BUY", 5, "LIMIT", price=1, product="CNC"))


def test_status_mapping():
    r = {"order_id": "1", "tradingsymbol": "TCS", "transaction_type": "BUY", "quantity": 10, "status": "COMPLETE",
         "filled_quantity": 10, "average_price": 100.5, "tag": "t"}
    o = to_order(r)
    assert o.terminal and o.avg_price == 100.5 and clean_tag("a-b_c!") == "abc"

"""Phase A: Groww F&O adapter against a recording fake SDK. Chain/margin RESPONSE shapes are UNVERIFIED against the live API."""
from datetime import date, timedelta

import pandas as pd
import pytest

from app.brokers.base import BrokerError, OrderRejected, OrderRequest
from app.brokers.groww.broker import GrowwBroker
from app.brokers.groww.fno import InstrumentMaster, parse_chain, validate_order, round_tick, margin_required

EXP = (date.today() + timedelta(days=7)).isoformat()
ROWS = [
    dict(exchange="NSE", trading_symbol="NIFTYTESTCE", underlying_symbol="NIFTY", instrument_type="CE", segment="FNO", expiry_date=EXP,
         strike_price=24000, lot_size=65, tick_size=0.05, freeze_quantity=1801, buy_allowed=1, sell_allowed=1, is_reserved=0),
    dict(exchange="NSE", trading_symbol="NIFTYTESTPE", underlying_symbol="NIFTY", instrument_type="PE", segment="FNO", expiry_date=EXP,
         strike_price=24000, lot_size=65, tick_size=0.05, freeze_quantity=1801, buy_allowed=1, sell_allowed=1, is_reserved=0),
    dict(exchange="NSE", trading_symbol="RESV", underlying_symbol="MIDCPNIFTY", instrument_type="CE", segment="FNO", expiry_date=EXP,
         strike_price=100, lot_size=120, tick_size=0.05, freeze_quantity=2801, buy_allowed=1, sell_allowed=1, is_reserved=1),
    dict(exchange="NSE", trading_symbol="TCS", underlying_symbol="", instrument_type="EQ", segment="CASH", expiry_date="",
         strike_price=0, lot_size=1, tick_size=0.05, freeze_quantity=0, buy_allowed=1, sell_allowed=1, is_reserved=0),
]
MASTER = InstrumentMaster(pd.DataFrame(ROWS))

CHAIN = {"underlying_ltp": 24010.5, "strikes": {"24000": {
    "CE": {"trading_symbol": "NIFTYTESTCE", "ltp": 120.0, "bid_price": 119.5, "ask_price": 120.5, "open_interest": 1000, "volume": 500,
           "greeks": {"delta": 0.52, "gamma": 0.001, "theta": -9, "vega": 11, "iv": 14.2}},
    "PE": {"trading_symbol": "NIFTYTESTPE", "ltp": 100.0, "bid_price": 99.0, "ask_price": 101.0, "open_interest": 1500, "volume": 400,
           "greeks": {"delta": -0.48, "iv": 15.0}}}}}


class FakeG:
    SEGMENT_CASH, SEGMENT_FNO, PRODUCT_MIS, PRODUCT_NRML, EXCHANGE_NSE, VALIDITY_DAY = "CASH", "FNO", "MIS", "NRML", "NSE", "DAY"
    ORDER_TYPE_LIMIT, ORDER_TYPE_MARKET, ORDER_TYPE_STOP_LOSS, ORDER_TYPE_STOP_LOSS_MARKET = "LIMIT", "MARKET", "SL", "SL_M"
    TRANSACTION_TYPE_BUY, TRANSACTION_TYPE_SELL, SMART_ORDER_TYPE_OCO = "BUY", "SELL", "OCO"

    def __init__(self):
        self.calls, self.margin_resp, self.segments = [], {"total_requirement": 8000.0}, ["CASH", "FNO"]

    def place_order(self, **kw): self.calls.append(("place", kw)); return {"groww_order_id": "G1"}
    def create_smart_order(self, **kw): self.calls.append(("oco", kw)); return {"smart_order_id": "s1"}
    def get_order_detail(self, **kw): self.calls.append(("detail", kw)); return {"groww_order_id": kw["groww_order_id"], "order_status": "OPEN", "trading_symbol": "NIFTYTESTCE", "transaction_type": "BUY", "quantity": 65}
    def get_user_profile(self): return {"active_segments": self.segments, "nse_enabled": True}
    def get_available_margin_details(self): return {"clear_cash": 50000.0}
    def get_option_chain(self, **kw): self.calls.append(("chain", kw)); return CHAIN
    def get_order_margin_details(self, **kw): self.calls.append(("margin", kw)); return self.margin_resp
    def get_positions_for_user(self, segment=None): self.calls.append(("pos", segment)); return {"positions": [{"trading_symbol": "NIFTYTESTCE", "quantity": 65, "net_price": 120}]} if segment == "FNO" else {"positions": []}
    def get_order_list(self, **kw): return {"order_list": []}


def broker(g, product="MIS"):
    class C:
        def __init__(self): self.g = g
        def read(self, fn, *a, **kw): return getattr(g, fn)(*a, **kw)
        def write(self, fn, **kw): return getattr(g, fn)(**kw)
    return GrowwBroker(C(), master=MASTER, fno_product=product)


def test_master_facts_and_validation():
    ins = MASTER.get("NIFTYTESTCE")
    assert ins.lot == 65 and ins.max_order_qty == 1755 and MASTER.lot("NIFTY") == 65
    assert validate_order(ins, "BUY", 65, 120.05) is None
    assert "multiple of lot" in validate_order(ins, "BUY", 70, 120.0)
    assert "freeze" in validate_order(ins, "BUY", 65 * 28, 120.0)
    assert "tick" in validate_order(ins, "BUY", 65, 120.03)
    assert "reserved" in validate_order(MASTER.get("RESV"), "BUY", 120, 10.0)
    assert round_tick(120.03, 0.05, up=True) == 120.05 and round_tick(120.03, 0.05, up=False) == 120.0


def test_option_order_goes_to_fno_segment_with_configured_product():
    g = FakeG(); b = broker(g)
    b.place_order(OrderRequest("NIFTYTESTCE", "BUY", 65, "LIMIT", price=120.5, tag="k1"))
    kw = g.calls[-1][1]
    assert kw["segment"] == "FNO" and kw["product"] == "MIS" and kw["quantity"] == 65 and kw["exchange"] == "NSE"
    b2 = broker(FakeG(), product="NRML"); b2.place_order(OrderRequest("NIFTYTESTCE", "BUY", 65, "LIMIT", price=120.5))
    assert b2.g.calls[-1][1]["product"] == "NRML"
    b.place_order(OrderRequest("TCS", "BUY", 1, "LIMIT", price=100.0))
    assert g.calls[-1][1]["segment"] == "CASH"                               # equity still routes to CASH


def test_bad_option_orders_are_rejected_before_the_wire():
    g = FakeG(); b = broker(g)
    for req in (OrderRequest("NIFTYTESTCE", "BUY", 50, "LIMIT", price=1.0), OrderRequest("NIFTYTESTCE", "BUY", 65, "MARKET"),
                OrderRequest("NIFTYTESTCE", "BUY", 65, "LIMIT", price=120.03)):
        with pytest.raises(OrderRejected):
            b.place_order(req)
    assert not [c for c in g.calls if c[0] == "place"]


def test_oco_for_an_option_uses_fno_segment_and_validates_lot():
    g = FakeG(); b = broker(g)
    b.place_protection("NIFTYTESTCE", "SELL", 65, 84.0, 180.0, tag="p1")
    kw = g.calls[-1][1]
    assert kw["segment"] == "FNO" and kw["product_type"] == "MIS" and kw["net_position_quantity"] == 65
    with pytest.raises(OrderRejected):
        b.place_protection("NIFTYTESTCE", "SELL", 30, 84.0, 180.0)


def test_positions_merge_both_segments():
    g = FakeG(); b = broker(g)
    assert [(p.symbol, p.qty) for p in b.positions()] == [("NIFTYTESTCE", 65)]
    assert [c[1] for c in g.calls if c[0] == "pos"] == ["CASH", "FNO"]


def test_chain_parse_and_derived_fields():
    ch = parse_chain(CHAIN, "NIFTY", EXP)
    ce = next(c for c in ch.contracts if c.kind == "CE")
    assert ch.spot == 24010.5 and ce.delta == 0.52 and ce.iv == 14.2 and ce.mid == 120.0 and ce.spread_pct == pytest.approx(0.833, abs=0.01)
    assert ch.pcr() == pytest.approx(1.5)
    with pytest.raises(BrokerError):
        parse_chain({"strikes": {}}, "NIFTY", EXP)                         # nothing usable: fail closed
    with pytest.raises(BrokerError):
        parse_chain({"underlying_ltp": 0, "strikes": CHAIN["strikes"]}, "NIFTY", EXP)


def test_fno_ready_fails_closed():
    g = FakeG(); b = broker(g)
    assert b.fno_ready() == []
    g.segments = ["CASH"]
    assert any("F&O segment not active" in w for w in b.fno_ready())
    g.segments = ["CASH", "FNO"]; g.get_option_chain = lambda **kw: (_ for _ in ()).throw(BrokerError("403 plan"))
    assert any("paid" in w for w in b.fno_ready())
    b.master = None
    assert b.fno_ready() == ["instrument master not loaded"]


def test_margin_check_is_read_only_and_fails_closed():
    g = FakeG(); b = broker(g)
    r = b.margin_check([{"symbol": "NIFTYTESTCE", "side": "BUY", "qty": 65, "price": 120.0}])
    assert r["ok"] and r["required"] == 8000 and not [c for c in g.calls if c[0] in ("place", "oco")]
    g.margin_resp = {"total_requirement": 90000.0}
    assert not b.margin_check([{"symbol": "NIFTYTESTCE", "side": "BUY", "qty": 65, "price": 120.0}])["ok"]
    g.margin_resp = {"weird": 1}
    r = b.margin_check([{"symbol": "NIFTYTESTCE", "side": "BUY", "qty": 65, "price": 120.0}])
    assert not r["ok"] and "not understood" in r["reason"] and margin_required({"weird": 1}) is None

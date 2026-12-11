from datetime import datetime
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from kiteconnect import KiteConnect

from app.brokers.base import OrderRequest
from app.brokers.zerodha.broker import ZerodhaBroker
from app.brokers.zerodha.zerodha_client import RateLimiter, ZerodhaClient
from app.brokers.zerodha.zerodha_instruments import InstrumentMaster
from app.brokers.zerodha.zerodha_websocket import ZerodhaTicker
from app.config import Settings
from app.market_data.providers import ReplayData
from app.notifications.notifier import Notifier
from app.trading.runner import Runner, market_open
from app.trading.system import TradingSystem
from tests.test_workflow import universe

IST = ZoneInfo("Asia/Kolkata")


def test_market_hours():
    assert market_open(datetime(2026, 12, 2, 10, 0, tzinfo=IST), [])
    assert not market_open(datetime(2026, 12, 2, 9, 0, tzinfo=IST), [])
    assert not market_open(datetime(2026, 12, 2, 15, 31, tzinfo=IST), [])
    assert not market_open(datetime(2026, 12, 5, 11, 0, tzinfo=IST), [])          # Saturday
    assert not market_open(datetime(2026, 12, 2, 11, 0, tzinfo=IST), ["2026-12-02"])


def test_runner_tick_runs_one_cycle_per_boundary_and_is_idle_when_closed(tmp_path):
    frames, idx = universe()
    s = Settings(database_url="sqlite://", secrets_dir=str(tmp_path), owner_pin="1")
    md = ReplayData(frames, idx); md.set_time(frames["TCS"].index[-8])
    sysm = TradingSystem(s, md=md, news_fetcher=lambda q: b"<rss><channel></channel></rss>", public_ip=lambda: None)
    r = Runner(sysm, Notifier(desktop=False))
    r.tick(datetime(2026, 12, 2, 7, 0, tzinfo=IST))
    assert not sysm.last_cycle
    t = datetime(2026, 12, 2, 10, 5, 20, tzinfo=IST)
    r.tick(t)
    first = sysm.last_cycle["at"]
    r.tick(t.replace(second=40))                         # same 5-minute boundary: no second cycle
    assert sysm.last_cycle["at"] == first
    r.tick(datetime(2026, 12, 2, 10, 10, 20, tzinfo=IST))
    assert sysm.last_cycle["at"] != first


def _kite():
    k = MagicMock()
    for name, v in vars(KiteConnect).items():
        if name.isupper():
            setattr(k, name, v)
    return k


def test_zerodha_broker_end_to_end_with_mocked_sdk(tmp_path):
    k = _kite()
    k.instruments.return_value = [
        {"exchange": "NSE", "tradingsymbol": "TCS", "instrument_token": 111, "instrument_type": "EQ", "segment": "NSE",
         "name": "TATA CONSULTANCY", "tick_size": 0.05},
        {"exchange": "NSE", "tradingsymbol": "JUNKBE", "instrument_token": 222, "instrument_type": "EQ", "segment": "NSE", "name": ""}]
    k.profile.return_value = {"user_id": "AB1234"}
    k.margins.return_value = {"available": {"live_balance": 48000.5}}
    k.quote.return_value = {"NSE:TCS": {"last_price": 3500.0, "volume": 10, "last_trade_time": datetime(2026, 12, 2, 10, 0),
                                        "depth": {"buy": [{"price": 3499.9}], "sell": [{"price": 3500.1}]}}}
    k.place_order.return_value = "9001"
    k.orders.return_value = [{"order_id": "9001", "tradingsymbol": "TCS", "transaction_type": "BUY", "quantity": 5,
                              "status": "COMPLETE", "filled_quantity": 5, "average_price": 3500.0, "tag": "abc"}]
    k.positions.return_value = {"day": [{"tradingsymbol": "TCS", "quantity": 5, "average_price": 3500.0, "last_price": 3501.0,
                                         "product": "MIS", "pnl": 5.0}]}
    c = ZerodhaClient("key", "tok", kite=k, limiter=RateLimiter(1000))
    inst = InstrumentMaster(c, str(tmp_path))
    assert inst.load() == 1 and inst.token("TCS") == 111 and not inst.tradable("JUNKBE")
    b = ZerodhaBroker(c, inst)
    assert b.profile()["user_id"] == "AB1234" and b.funds() == 48000.5 and b.is_live
    q = b.quote(["TCS"])["TCS"]
    assert q.spread_pct == pytest.approx(0.0057, abs=1e-3) and q.source == "zerodha"
    assert b.place_order(OrderRequest("TCS", "BUY", 5, "LIMIT", price=3501.0, tag="abc")) == "9001"
    assert b.find_by_tag("abc").filled_qty == 5
    assert b.positions()[0].qty == 5
    with pytest.raises(Exception):
        b.place_order(OrderRequest("NOTLISTED", "BUY", 1, "LIMIT", price=1.0))


def test_ticker_wiring_and_staleness():
    holder = {}
    class FakeTicker:
        MODE_FULL = "full"
        def __init__(self, *a, **kw): holder["t"] = self
        def connect(self, threaded=False): holder["connected"] = True
        def subscribe(self, toks): holder["sub"] = toks
        def set_mode(self, m, toks): holder["mode"] = m
        def close(self): pass
    tk = ZerodhaTicker("k", "t", {111: "TCS"}, ticker_factory=FakeTicker)
    tk.start([111])
    assert holder["connected"]
    tk._on_connect(holder["t"], {})
    assert holder["sub"] == [111] and tk.connected
    assert not tk.healthy()                               # no ticks yet
    tk._on_ticks(holder["t"], [{"instrument_token": 111, "last_price": 3500.0, "depth": {}}])
    assert tk.healthy() and tk.get(["TCS"])["TCS"].ltp == 3500.0
    tk._on_close(holder["t"], 1006, "gone")
    assert not tk.healthy()

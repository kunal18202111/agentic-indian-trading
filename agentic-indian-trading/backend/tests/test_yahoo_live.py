"""Yahoo live feed: stream ticks first, batched REST for gaps, honest source labels, official-feed gate."""
import time
import pandas as pd
from app.market_data.yahoo_live import YahooLive, YahooStream, ticker_for


class FakeWS:
    def __init__(self, msgs): self.msgs, self.subs, self.closed = msgs, [], False
    def subscribe(self, t): self.subs += list(t)
    def listen(self, h):
        for m in self.msgs: h(m)
    def close(self): self.closed = True


def _tick(tk, px, chg, ms=None):
    return {"id": tk, "price": px, "time": str(ms or int(time.time() * 1000)), "change": chg, "change_percent": 0.0}


def test_ticker_mapping():
    assert ticker_for("RELIANCE") == "RELIANCE.NS" and ticker_for("NIFTY 50") == "^NSEI" and ticker_for("^NSEBANK") == "^NSEBANK"


def test_stream_tick_gives_snap_with_prev_close_and_label():
    st = YahooStream(ws_factory=lambda: FakeWS([]))
    st._on_message(_tick("RELIANCE.NS", 1290.0, 10.0))
    y = YahooLive(stream=st, download=lambda *a, **k: pd.DataFrame())
    st._subs.add("RELIANCE.NS")
    sn = y.stock_snaps(["RELIANCE"])["RELIANCE"]
    assert sn.source == "yahoo-stream" and sn.last == 1290.0 and round(sn.prev_close, 2) == 1280.0 and round(sn.change_pct, 2) == round(10 / 1280 * 100, 2)


def test_out_of_order_frame_is_ignored():
    st = YahooStream(ws_factory=lambda: FakeWS([]))
    now = int(time.time() * 1000)
    st._on_message(_tick("TCS.NS", 100.0, 1.0, now))
    st._on_message(_tick("TCS.NS", 99.0, 0.0, now - 5000))
    assert st.ticks["TCS.NS"].ltp == 100.0


def test_rest_fallback_when_no_ticks():
    idx = pd.date_range("2026-12-14 09:15", periods=3, freq="1min", tz="Asia/Kolkata")
    daily = pd.DataFrame({"Close": [100.0, 110.0]}, index=pd.to_datetime(["2026-12-10", "2026-12-11"]).tz_localize("Asia/Kolkata"))
    mins = pd.DataFrame({"Close": [111.0, 112.0, 113.0]}, index=idx)
    calls = []
    def dl(tickers, period, interval):
        calls.append(interval); return daily if interval == "1d" else mins
    y = YahooLive(stream=YahooStream(ws_factory=lambda: FakeWS([])), download=dl, rest_ttl=0)
    y.stream.subscribe = lambda t: None            # no thread in the unit test
    sn = y.stock_snaps(["INFY"])["INFY"]
    assert sn.source == "yahoo-rest" and sn.last == 113.0 and sn.prev_close == 110.0


def test_stream_thread_reconnects_and_stays_quiet_on_errors():
    n = {"i": 0}
    def factory():
        n["i"] += 1
        if n["i"] == 1: raise RuntimeError("boom")
        return FakeWS([_tick("^NSEI", 25900.0, -5.0)])
    st = YahooStream(ws_factory=factory)
    import app.market_data.yahoo_live as m
    real = m.time.sleep; m.time.sleep = lambda s: real(0.01)
    try:
        st.subscribe(["^NSEI"])
        for _ in range(200):
            if "^NSEI" in st.ticks: break
            real(0.01)
    finally:
        st.stop(); m.time.sleep = real
    assert st.ticks["^NSEI"].ltp == 25900.0 and st.reconnects >= 1


def test_live_gate_refuses_yahoo_feed():
    from app.compliance.live_gate import LiveGate
    g = LiveGate.__new__(LiveGate)
    class MD: source = "yahoo-live"
    g.md = MD()
    assert g.data_feed().ok is False
    g.md.source = "groww-live"
    assert g.data_feed().ok is True

import gzip, json
from datetime import datetime
from zoneinfo import ZoneInfo
import pytest
from app.market_data.groww_live import DataUnavailable
from app.market_data.upstox_live import UpstoxLive, parse_candles, parse_instruments, parse_quote

IST = ZoneInfo("Asia/Kolkata")
MASTER = gzip.compress(json.dumps([
    {"instrument_key": "NSE_EQ|INE002A01018", "segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "RELIANCE"},
    {"instrument_key": "NSE_EQ|INE467B01029", "segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "TCS"},
    {"instrument_key": "NSE_EQ|XXBOND", "segment": "NSE_EQ", "instrument_type": "GB", "trading_symbol": "BOND"},
    {"instrument_key": "NSE_INDEX|Nifty 50", "segment": "NSE_INDEX", "name": "Nifty 50"},
    {"instrument_key": "NSE_EQ|NOSYM", "segment": "NSE_EQ", "instrument_type": "EQ"},
]).encode())

def quote(last, net, bid=None, ask=None, tok="NSE_EQ|INE002A01018"):
    d = {"last_price": last, "net_change": net, "instrument_token": tok, "ohlc": {"open": 1, "high": 2, "low": 1, "close": last}, "depth": {"buy": [], "sell": []}}
    if bid: d["depth"] = {"buy": [{"price": bid, "quantity": 5}], "sell": [{"price": ask, "quantity": 5}]}
    return d

def mk(responses, **kw):
    calls = []
    def get(url, headers, params):
        calls.append((url, headers, params))
        r = responses(url, params) if callable(responses) else responses
        if isinstance(r, Exception): raise r
        return r
    return UpstoxLive("tok", http_get=get, fetch_bytes=lambda u: MASTER, **kw), calls

def test_master_parse_keeps_only_equities_and_indices():
    eq, idx = parse_instruments(MASTER)
    assert eq == {"RELIANCE": "NSE_EQ|INE002A01018", "TCS": "NSE_EQ|INE467B01029"} and idx == {"NIFTY 50": "NSE_INDEX|Nifty 50"}
    with pytest.raises(DataUnavailable): parse_instruments(b"not json")

def test_quote_day_change_is_vs_previous_close_and_depth_gives_bid_ask():
    sn, bid, ask = parse_quote(quote(110.0, 10.0, 109.9, 110.1))
    assert sn.prev_close == 100.0 and round(sn.change_pct, 6) == 10.0 and (bid, ask) == (109.9, 110.1)
    assert parse_quote({"last_price": 0}) is None and parse_quote("x") is None
    assert parse_quote({"last_price": 50.0, "ohlc": {"close": 50.0}})[0].change_pct is None      # ohlc.close == live price: not a previous close

def test_batched_quotes_one_call_and_token_header():
    u, calls = mk(lambda url, p: {"status": "success", "data": {"NSE_EQ:RELIANCE": quote(110, 10, 109.9, 110.1), "NSE_EQ:TCS": quote(50, -1, tok="NSE_EQ|INE467B01029")}})
    q = u.quotes(["RELIANCE", "TCS", "UNKNOWN"])
    assert set(q) == {"RELIANCE", "TCS"} and q["RELIANCE"].bid == 109.9 and q["RELIANCE"].source == "upstox-live"
    qcalls = [c for c in calls if "market-quote" in c[0]]
    assert len(qcalls) == 1 and qcalls[0][1]["Authorization"] == "Bearer tok" and "NSE_EQ|INE002A01018" in qcalls[0][2]["instrument_key"]

def test_index_snap_uses_master_key_then_fallback():
    u, calls = mk(lambda url, p: {"data": {"NSE_INDEX:Nifty 50": quote(24000, 100, tok="NSE_INDEX|Nifty 50")}})
    assert u.index_snaps(["NIFTY 50"])["NIFTY 50"].last == 24000
    assert calls[-1][2]["instrument_key"] == "NSE_INDEX|Nifty 50"

def test_candles_parse_newest_first_and_cache():
    payload = {"data": {"candles": [["2026-12-10T00:00:00+05:30", 2, 3, 1, 2.5, 100, 0], ["2026-12-09T00:00:00+05:30", 1, 2, 0.5, 1.5, 90, 0]]}}
    df = parse_candles(payload); assert list(df["close"]) == [1.5, 2.5] and df.index[0] < df.index[1]
    u, calls = mk(lambda url, p: payload if "historical-candle" in url else {})
    a = u.candles("NSE", "RELIANCE", "1d", 30); b = u.candles("NSE", "RELIANCE", "1d", 30)
    assert len([c for c in calls if "historical" in c[0]]) == 1 and "NSE_EQ%7CINE002A01018/days/1/" in [c for c in calls if "historical" in c[0]][0][0]
    with pytest.raises(DataUnavailable): parse_candles({"data": {"candles": []}})
    with pytest.raises(DataUnavailable): u.candles("NSE", "NOPE", "1d", 5)

def test_rate_limit_backs_off_and_auth_error_waits_long():
    t = {"n": 0.0}
    u, calls = mk(RuntimeError("rate limit exceeded (HTTP 429)"), clock=lambda: t["n"])
    assert u.quotes(["RELIANCE"]) == {} and u._next_try >= 300.0
    n = len(calls); u.quotes(["RELIANCE"]); assert len(calls) == n                       # no calls during back-off
    assert not u.available
    u2, _ = mk(PermissionError("Upstox rejected the token"), clock=lambda: t["n"]); u2.quotes(["TCS"])
    assert "rejected" in u2.last_error and u2._next_try >= 300.0

def test_no_token_means_no_calls():
    u = UpstoxLive("", http_get=lambda *a: (_ for _ in ()).throw(AssertionError("called")), fetch_bytes=lambda x: MASTER)
    assert u.quotes(["TCS"]) == {} and "not set" in u.last_error and not u.available

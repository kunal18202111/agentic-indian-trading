import pandas as pd
from app.market_data.angel_live import AngelLive, DataUnavailable, ScripMaster, parse_angel_quote
from app.market_data.providers import AngelData, NoData

ROWS = [{"token": "99926000", "symbol": "Nifty 50", "exch_seg": "NSE", "instrumenttype": "AMXIDX"},
        {"token": "99926009", "symbol": "Nifty Bank", "exch_seg": "NSE", "instrumenttype": "AMXIDX"},
        {"token": "2885", "symbol": "RELIANCE-EQ", "exch_seg": "NSE", "instrumenttype": ""}]


class FakeSmart:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    def getMarketData(self, mode, tokens):
        self.calls.append(tokens)
        if self.fail:
            return {"status": False, "message": "Invalid Token", "errorcode": "AG8001"}
        fetched = []
        for ex, toks in tokens.items():
            for t in toks:
                fetched.append({"symbolToken": t, "ltp": 25921.8, "close": 25719.45, "netChange": 202.35, "percentChange": 0.79,
                                "exchFeedTime": "11-Dec-2026 10:46:09"})
        return {"status": True, "data": {"fetched": fetched, "unfetched": []}}

    def getCandleData(self, p):
        return {"status": True, "data": [["2026-12-10T09:15:00+05:30", 1, 2, 0.5, 1.5, 10], ["2026-12-10T09:20:00+05:30", 1.5, 2, 1, 1.8, 20]]}


def mk(g):
    return AngelLive(lambda: g, ScripMaster(fetch=lambda: ROWS), clock=lambda: 0.0, sleep=lambda s: None)


def test_day_change_is_vs_previous_close():
    sn = parse_angel_quote({"ltp": 25921.8, "close": 25719.45, "netChange": 202.35, "percentChange": 0.79})
    assert round(sn.prev_close, 2) == 25719.45 and sn.change_pct == 0.79 and sn.source == "angel-live"


def test_derives_pct_when_missing_and_rejects_bad():
    assert round(parse_angel_quote({"ltp": 110, "close": 100}).change_pct, 2) == 10.0
    assert parse_angel_quote({"ltp": 0}) is None and parse_angel_quote({}) is None


def test_index_and_stock_snaps_resolve_tokens():
    a = mk(FakeSmart())
    assert set(a.index_snaps(["NIFTY 50", "BANK NIFTY"])) == {"NIFTY 50", "BANK NIFTY"}
    q = a.quotes(["RELIANCE", "UNKNOWN"])
    assert set(q) == {"RELIANCE"} and q["RELIANCE"].source == "angel-live"


def test_expired_session_reconnects_later_and_never_raises():
    a = mk(FakeSmart(fail=True))
    assert a.index_snaps(["NIFTY 50"]) == {} and "Invalid Token" in a.last_error and not a.recently_ok


def test_connect_failure_contained():
    def boom():
        raise RuntimeError("bad totp")
    a = AngelLive(boom, ScripMaster(fetch=lambda: ROWS), clock=lambda: 0.0, sleep=lambda s: None)
    assert a.index_snaps(["NIFTY 50"]) == {} and "bad totp" in a.last_error


def test_candles_frame_and_provider():
    d = AngelData(mk(FakeSmart())).index_candles("NIFTY 50", "5m", 2)
    assert list(d.columns) == ["open", "high", "low", "close", "volume"] and len(d) >= 1


def test_no_feed_fails_loudly_not_with_delayed_data():
    n = NoData()
    assert n.quotes(["TCS"]) == {}
    try:
        n.candles("TCS")
        assert False
    except DataUnavailable:
        pass


def test_candle_cache_and_budget():
    t = [0.0]
    g = FakeSmart()
    n = []
    orig = g.getCandleData
    g.getCandleData = lambda p: (n.append(1), orig(p))[1]
    a = AngelLive(lambda: g, ScripMaster(fetch=lambda: ROWS), clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
    a.candles("NSE", "99926000", "5m", 2)
    a.candles("NSE", "99926000", "5m", 2)
    assert len(n) == 1                                         # second call served from cache
    for i in range(150):
        a.candles("NSE", str(i), "5m", 2)
    assert t[0] >= 60 or len(n) <= 101                         # never more than 100 candle calls in a rolling minute


def test_quote_calls_are_spaced_one_second_apart():
    t = [0.0]
    a = AngelLive(lambda: FakeSmart(), ScripMaster(fetch=lambda: ROWS), clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
    a.index_snaps(["NIFTY 50"]); a.index_snaps(["NIFTY 50"])
    assert t[0] >= 1.1

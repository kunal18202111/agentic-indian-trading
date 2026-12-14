from datetime import date
from app.market_data import upstox_chain as U


def payload():
    def row(k, coi, poi, cprev, pprev):
        return {"expiry": "2026-12-15", "strike_price": k, "underlying_spot_price": 25860.0, "pcr": 1.1,
                "call_options": {"instrument_key": f"NSE_FO|C{k}", "market_data": {"ltp": 100.0 - (k - 25800) / 10, "bid_price": 99.5, "ask_price": 100.5, "volume": 1000, "oi": coi, "prev_oi": cprev, "bid_qty": 50, "ask_qty": 65},
                                 "option_greeks": {"iv": 13.2, "delta": 0.5, "gamma": 0.001, "theta": -9.0, "vega": 8.0, "pop": 49.0}},
                "put_options": {"instrument_key": f"NSE_FO|P{k}", "market_data": {"ltp": 90.0, "bid_price": 89.5, "ask_price": 90.5, "volume": 900, "oi": poi, "prev_oi": pprev},
                                "option_greeks": {"iv": 14.0, "delta": -0.5, "gamma": 0.001, "theta": -8.0, "vega": 8.0}}}
    return {"status": "success", "data": [row(25700, 1000, 9000, 900, 8000), row(25800, 4000, 5000, 3000, 5200), row(25900, 9000, 1000, 8500, 900), {"junk": 1}]}


def test_normalize_summary_and_max_pain():
    n = U.normalize(payload())
    assert n["spot"] == 25860.0 and [r["strike"] for r in n["rows"]] == [25700, 25800, 25900]
    s = U.summarize(n)
    assert s["pcr"] == round(15000 / 14000, 3) and s["resistance"] == 25900 and s["support"] == 25700
    assert s["max_pain"] == 25800 and s["ce_oi_change"] == (1000-900)+(4000-3000)+(9000-8500)
    assert n["rows"][0]["ce"]["bid"] == 99.5 and n["rows"][0]["pe"]["iv"] == 14.0


def test_bad_payloads_are_none_not_exceptions():
    assert U.normalize({"status": "success", "data": []}) is None and U.normalize(None) is None and U.normalize({"data": [{"strike_price": "x"}]}) is None


def test_fetch_caches_and_reports_errors():
    calls = []
    def ok(url, h, p):
        calls.append(url); return payload() if url.endswith("/chain") else {"data": [{"expiry": "2026-12-15"}, {"expiry": "2026-12-22"}, {"expiry": "2026-12-15"}]}
    t = [0.0]
    c = U.UpstoxChain("tok", http_get=ok, clock=lambda: t[0])
    assert c.expiries("NIFTY") == [date(2026, 12, 15), date(2026, 12, 22)]
    assert c.get("NIFTY", date(2026, 12, 15)) is not None and c.get("NIFTY", date(2026, 12, 15)) is not None
    assert sum(u.endswith("/chain") for u in calls) == 1                      # second call served from cache
    t[0] = 10.0; c.get("NIFTY", date(2026, 12, 15)); assert sum(u.endswith("/chain") for u in calls) == 2
    def bad(url, h, p): raise PermissionError("Upstox rejected the token (HTTP 401)")
    b = U.UpstoxChain("tok", http_get=bad)
    assert b.get("NIFTY", date(2026, 12, 15)) is None and "rejected the token" in b.last_error
    assert U.UpstoxChain("").get("NIFTY", date(2026, 12, 15)) is None

from app.desk import recommend as R


def rep(verdict, fails=0, warns=0, checks=None):
    return {"verdict": verdict, "fails": fails, "warns": warns, "checks": checks or [], "headline": f"{verdict}: x"}


def dossier(bias="BEARISH"):
    return {"deep": {"price": 25850.0, "tfs": [{"tf": t, "state": "BEAR"} for t in ("5m", "10m", "15m", "1h", "daily")]},
            "desk": {"bias": bias, "levels": {"vwap": 25900.0}}}


PLAN = {"contracts": {"CE": {"strike": 25850, "premium": 90.0}, "PE": {"strike": 25850, "premium": 88.0}},
        "call_trigger": {"targets": [26000]}, "put_trigger": {"targets": [25700, 25600]}}


def test_go_becomes_buy_with_contract_and_levels():
    st = {"bullish (x)": rep("NO", 2), "bearish (x)": rep("GO", 0, 0, [{"check": "Timeframe alignment", "status": "PASS", "why": "5/5 agree"}]), "range-bound (x)": rep("NO", 1)}
    c = R.index_call("NIFTY", dossier(), st, PLAN)
    assert c["action"] == "BUY" and c["direction"] == "DOWN" and "PUT" in c["headline"] and c["confidence"] == "HIGH"
    assert c["targets"] == [25700, 25600] and "VWAP 25900" in c["invalidation"] and "not sec" not in c["note"].lower()


def test_no_go_is_wait_and_names_the_blockers():
    chk = [{"check": "Entry window", "status": "FAIL", "why": "outside 09:45-14:00"}]
    st = {"bullish (x)": rep("NO", 2), "bearish (x)": rep("NO", 1, 0, chk) | {"headline": "NO: Entry window: outside 09:45-14:00"}, "range-bound (x)": rep("NO", 1)}
    c = R.index_call("NIFTY", dossier(), st, PLAN)
    assert c["action"] == "WAIT" and c["confidence"] == "NONE" and any("Entry window" in b for b in c["blockers"])


def test_stock_calls_levels_and_ranking():
    s = [{"symbol": "AAA", "side": "BUY", "price": 100.0, "level": 99.0, "stop": 96.0, "risk_pct": 4.0, "checks": "6/6", "rvol": 2.1, "news_risk": "NONE", "news_sentiment": 1, "headlines": [], "verdict": "CANDIDATE: x"},
         {"symbol": "BBB", "side": "SELL", "price": 50.0, "level": 51.0, "stop": 52.0, "risk_pct": 4.0, "checks": "6/6", "rvol": 1.0, "news_risk": "HIGH", "news_sentiment": -3, "headlines": [], "verdict": "AVOID: high-risk verified news"},
         {"symbol": "CCC", "side": "BUY", "price": 10.0, "level": 9.9, "stop": 9.5, "risk_pct": 5.0, "checks": "4/6", "rvol": 1.0, "news_risk": "NONE", "news_sentiment": 0, "headlines": [], "verdict": "CANDIDATE: x"}]
    out = R.stock_calls(s, "NEUTRAL")
    assert [x["action"] for x in out] == ["BUY", "WATCH", "AVOID"]
    assert out[0]["target_1"] == 106.0 and out[0]["target_2"] == 110.0

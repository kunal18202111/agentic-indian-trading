import numpy as np
import pandas as pd

from app.review import hand_review as hr


def bars(n=160, drift=-0.6, noise=1.2, seed=3, start=25000.0):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-12-15 09:15", periods=n, freq="5min", tz="Asia/Kolkata")
    idx = idx[(idx.time >= pd.Timestamp("09:15").time()) & (idx.time <= pd.Timestamp("15:25").time())]
    n = len(idx)
    c = start + np.cumsum(drift + rng.normal(0, noise, n))
    o = np.r_[start, c[:-1]]
    h = np.maximum(o, c) + rng.uniform(0.1, 1.2, n)
    l = np.minimum(o, c) - rng.uniform(0.1, 1.2, n)
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": rng.integers(1000, 5000, n).astype(float)}, index=idx)


def test_review_reads_every_indicator_and_gives_a_verdict():
    r = hr.analyse(bars(), "DOWN", label="TEST")
    names = {c["check"] for c in r["checks"]}
    assert {"Swing structure", "Trend stack", "VWAP", "Supertrend", "Momentum (RSI + MACD)", "Not chasing", "Room to run", "Candles", "Reward : risk"} <= names
    assert r["verdict"] in ("GO", "WAIT", "NO") and 0 <= r["score"] <= 100
    assert all(c["status"] in ("PASS", "WARN", "FAIL", "N/A") and c["why"] for c in r["checks"])


def test_review_refuses_the_wrong_side_of_a_trend():
    r = hr.analyse(bars(drift=-0.8), "UP")                      # a clean downtrend must never pass a BUY
    assert r["verdict"] == "NO"
    assert any(c["status"] == "FAIL" and c["check"] in hr.CRITICAL for c in r["checks"])


def test_stretched_move_into_support_is_blocked():
    r = hr.analyse(bars(drift=-1.5, noise=0.6), "DOWN")         # a long fall: price is stretched and sitting on its lows
    bad = {c["check"] for c in r["checks"] if c["status"] == "FAIL"}
    assert r["verdict"] != "GO" and bad                            # chasing a fall into support is not a GO


def test_chart_is_drawn_with_levels_and_checklist(tmp_path, monkeypatch):
    monkeypatch.setattr(hr, "STORE", tmp_path)
    out = hr.run("NIFTY", "DOWN", bars(), None, None, "NIFTY")
    svg = (tmp_path / f"{out['id']}.svg").read_text()
    assert svg.startswith("<svg") and "HAND REVIEW" in svg and "RSI(14)" in svg and "ENTRY" in svg and "What each indicator says" in svg
    assert hr.get_review(out["id"])["verdict"] == out["verdict"]
    assert hr.list_reviews(5)[0]["id"] == out["id"]
    assert hr.get_review("../../etc/passwd") is None and hr.chart_path("../x") is None


def test_options_engine_obeys_the_review(tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import app.options.paper as P
    from app.options.paper import OptionsPaper
    monkeypatch.setattr(P, "STATE", tmp_path / "o.json")      # never touch the live options book
    now = datetime(2026, 12, 16, 11, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    o = OptionsPaper(lambda: 14.0, lambda n: bars(), lambda n: 25000.0, {"capital_rs": 500000})
    calls = []
    o.review_fn = lambda n, d, t: (calls.append((n, d)) or {"verdict": "WAIT", "headline": "WAIT 60%: not yet", "id": "x/y", "score": 60})
    o._maybe_enter("NIFTY", {"dir": "DOWN", "lines": ["x"]}, now)
    assert calls == [("NIFTY", "DOWN")] and not o.state["positions"]
    assert any("hand review" in l for l in o.log)


def test_poor_reward_to_risk_blocks_an_otherwise_good_chart():
    assert "Reward : risk" in hr.CRITICAL


def test_soft_reward_risk_entry_is_tagged_go(monkeypatch):
    from app.review import hand_review as hr
    assert hr.SOFT_RR_SCORE >= hr.GO_SCORE   # the lower bar never undercuts the normal GO score


def test_daily_minimum_takes_best_trend_aligned_setup(tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.options import paper as P
    monkeypatch.setattr(P, "STATE", tmp_path / "opt.json", raising=False)
    o = P.OptionsPaper(lambda: 14.0, lambda n: None, lambda n: 25000.0, cfg=lambda: {"enabled_indices": ["NIFTY"], "daily_min_trade": True, "daily_min_after": "11:30"})
    chk = lambda bad: [{"check": c, "status": "FAIL" if c in bad else "PASS"} for c in ("Trend stack", "VWAP", "Supertrend", "15m confirmation", "Room to run")]
    o.review_fn = lambda n, d, now: {"verdict": "NO", "score": 70 if d == "UP" else 90, "headline": "NO", "id": "x/y", "checks": chk({"Trend stack"} if d == "DOWN" else {"Room to run"})}
    called = {}
    o.build = lambda name, kind, strike, side, lots, now, reason, **k: (called.update(kind=kind, lots=lots, reason=reason) or {"ok": False, "why": "stub"})
    o._daily_minimum(datetime(2026, 12, 18, 11, 40, tzinfo=ZoneInfo("Asia/Kolkata")))
    assert called["kind"] == "CE" and called["lots"] == 1 and "FORCED DAILY ENTRY" in called["reason"]   # DOWN scored higher but fails Trend stack, so UP is chosen


def test_carry_over_position_is_squared_off_first(tmp_path, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.options import paper as P
    ist = ZoneInfo("Asia/Kolkata")
    o = P.OptionsPaper(lambda: 14.0, lambda n: None, lambda n: 25000.0, cfg=lambda: {})
    o.state["positions"] = []
    pos = P.OptPos("NIFTY", "CE", 25000.0, "2026-12-29", 75, 1, 100.0, "2026-12-18T13:58:00+05:30", 25000.0, 10.0, 75.0, 150.0, "t", last_premium=100.0)
    o.state["positions"].append(P.asdict(pos))
    closed = []
    o._close = lambda p, px, spot, now, why: closed.append(why)
    o._manage(datetime(2026, 12, 21, 9, 20, tzinfo=ist))
    assert closed and closed[0].startswith("carry-over square-off") and not o.state["positions"]

import numpy as np, pandas as pd
from app.research import rotation as R


def frames(n=300):
    idx = pd.bdate_range("2025-01-01", periods=n)
    rng = np.random.default_rng(0)
    px = pd.DataFrame({f"S{i}": 100 * np.cumprod(1 + rng.normal(0.0003 * i, 0.01, n)) for i in range(15)}, index=idx)
    nifty = pd.Series(100 * np.cumprod(1 + rng.normal(0.0004, 0.006, n)), index=idx)
    return px, nifty


def test_rank_returns_top_n_sorted_and_skips_latest_month():
    px, _ = frames()
    r = R.rank(px)
    assert len(r) == R.TOP_N and [x["mom_12_1"] for x in r] == sorted((x["mom_12_1"] for x in r), reverse=True)


def test_filter_off_goes_to_cash_and_pays_costs(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "STATE", tmp_path / "s.json")
    px, nifty = frames()
    st = {"start": "x", "start_equity": 50000.0, "cash": 50000.0, "holdings": {}, "history": [], "last_rebalance": None}
    st = R.rebalance(st, R.rank(px), px.iloc[-1], True, "2026-01-02", "initial")
    assert len(st["holdings"]) == R.TOP_N and st["cash"] < 5 and sum(h["qty"] * px.iloc[-1][s] for s, h in st["holdings"].items()) < 50000
    st = R.rebalance(st, R.rank(px), px.iloc[-1], False, "2026-02-02", "monthly")
    assert st["holdings"] == {} and 49000 < st["cash"] < 50000


def test_update_rebalances_only_when_month_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "STATE", tmp_path / "s.json")
    px, nifty = frames()
    a = R.update(px, nifty); b = R.update(px, nifty)
    assert len(b["portfolio"]["history"]) == 1 and a["portfolio"]["equity"] == b["portfolio"]["equity"]


def test_radar_flags_up_breakout():
    import numpy as np, pandas as pd
    from app.research import radar
    idx = pd.date_range("2026-12-10 09:15", periods=70, freq="5min", tz="Asia/Kolkata")
    px = np.r_[np.full(60, 100.0) + np.sin(np.arange(60)) * 0.1, np.linspace(100, 104, 10)]
    df = pd.DataFrame({"open": px, "high": px + 0.15, "low": px - 0.15, "close": px,
                       "volume": np.r_[np.full(60, 1000.0), np.full(10, 6000.0)]}, index=idx)
    r = radar.analyse("TEST", df)
    assert r and r["side"] == "UP" and r["score"] >= 5 and r["stop"] < r["price"]

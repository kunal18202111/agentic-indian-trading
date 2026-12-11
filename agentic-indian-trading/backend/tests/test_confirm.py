import numpy as np, pandas as pd
from app.agents import confirm as C


def bars(n=150, drift=0.0004, seed=1):
    idx = pd.date_range("2026-12-08 09:15", periods=n, freq="5min", tz="Asia/Kolkata")
    idx = idx[(idx.time >= pd.Timestamp("09:15").time()) & (idx.time <= pd.Timestamp("15:25").time())]
    rng = np.random.default_rng(seed); c = 100 * np.cumprod(1 + rng.normal(drift, 0.002, len(idx)))
    return pd.DataFrame({"open": c * 0.9995, "high": c * 1.001, "low": c * 0.999, "close": c, "volume": rng.integers(1000, 5000, len(idx))}, index=idx)


def test_streak_counts_and_resets():
    st = {}
    C.update_streak(st, ["A", "B"]); C.update_streak(st, ["A"]); C.update_streak(st, ["A", "B"])
    assert st == {"A": 3, "B": 1}


def test_resample_keeps_only_complete_bars():
    d = bars(40).iloc[:-1]                                    # drop one 5m bar so the last 15m bar is incomplete
    r = C.resample_complete(d, 15)
    assert (r.index[-1] + pd.Timedelta(minutes=15)) <= d.index[-1] + pd.Timedelta(minutes=5)


def test_mtf_report_blocks_downtrend_and_explains():
    down = bars(150, drift=-0.0012)
    rep = C.mtf_report(down)
    assert rep["passed"] is False and rep["fails"] and any("15m" in l for l in rep["lines"])


def test_fundamental_veto_only_for_loss_making():
    assert C.fundamental_lines({"ok": True, "margin": -0.05})[1]
    assert C.fundamental_lines({"ok": True, "margin": 0.12, "pe": 20})[1] is None
    assert C.fundamental_lines({"ok": False})[1] is None

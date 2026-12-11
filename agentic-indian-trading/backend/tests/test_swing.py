import numpy as np, pandas as pd
from app.research.swing import SwingCfg, size_position, symbol_trades, portfolio

def _df(prices, gap_at=None):
    idx = pd.bdate_range("2018-01-01", periods=len(prices)); p = np.array(prices, float)
    o = p.copy()
    return pd.DataFrame({"open": o, "high": p * 1.01, "low": p * 0.99, "close": p}, index=idx)

def test_size_never_rounds_up_and_caps_cash():
    assert size_position(50000, 0.01, 100, 95, 10000) == 100          # 500/5
    assert size_position(50000, 0.01, 100, 99.9, 10000) == 100        # cash cap
    assert size_position(50000, 0.01, 1000, 900, 10000) == 5          # risk 500/100 = 5
    assert size_position(50000, 0.01, 100, 100, 10000) == 0

def test_event_calendar_blocks_and_fails_closed():
    n = 400; p = list(np.linspace(100, 100, 300)) + list(np.linspace(100, 200, 100))
    d = _df(p); up = pd.Series(True, index=d.index)
    base = symbol_trades("X", d, up, SwingCfg(n=20))
    assert base
    assert symbol_trades("X", d, up, SwingCfg(n=20), blocked=lambda s, t: True) == []
    assert symbol_trades("X", d, up, SwingCfg(n=20, require_calendar=True)) == []

def test_gap_through_stop_fills_at_open_not_stop():
    p = list(np.full(300, 100.0)) + list(np.linspace(100, 130, 30)) + [60.0] * 40
    d = _df(p); d.loc[d.index[330]:, "high"] = 61; d.loc[d.index[330]:, "low"] = 59
    tr = symbol_trades("X", d, pd.Series(True, index=d.index), SwingCfg(n=20))
    assert any(t["why"] == "gap_stop" and t["exit"] == 60.0 and t["r"] < -1 for t in tr)

def test_portfolio_respects_max_positions():
    ts = [{"entry_date": pd.Timestamp("2020-01-01") + pd.Timedelta(days=i), "exit_date": pd.Timestamp("2020-06-01"), "entry": 100.0, "stop": 90.0, "net_ps": 5.0} for i in range(10)]
    r = portfolio(ts, capital=50000, max_pos=3)
    assert r["taken"] == 3 and r["skipped"] == 7

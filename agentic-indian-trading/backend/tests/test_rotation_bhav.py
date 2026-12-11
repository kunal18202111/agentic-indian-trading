import numpy as np, pandas as pd
from app.data.bhavcopy import parse_bhavcopy, adjusted_close, PITUniverse
from app.research.rotation_bt import Costs, Tax, tax_for_year, RotCfg, run_rotation

OLD = "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP\nAAA,EQ,10,11,9,10.5,10,100,1000,02-JAN-2020\nBBB,BE,1,1,1,1,1,1,1,02-JAN-2020\n"

def test_parse_old_layout_keeps_eq_only():
    df = parse_bhavcopy(OLD)
    assert list(df.symbol) == ["AAA"]

def test_parse_rejects_unknown_layout():
    import pytest
    with pytest.raises(ValueError):
        parse_bhavcopy("a,b\n1,2\n")

def test_split_adjustment():
    idx = pd.date_range("2020-01-01", periods=3)
    close = pd.DataFrame({"X": [100.0, 50.0, 51.0]}, index=idx)
    prev = pd.DataFrame({"X": [np.nan, 50.0, 50.0]}, index=idx)      # 2:1 split on day 2
    adj = adjusted_close(close, prev)
    assert abs(adj["X"].iloc[0] - 50.0) < 1e-6 and abs(adj["X"].iloc[2] - 51.0) < 1e-6

def test_pit_uses_only_prior_data_and_keeps_delisted():
    idx = pd.date_range("2020-01-01", periods=150)
    close = pd.DataFrame({"A": 10.0, "DEAD": 10.0}, index=idx); close.loc[idx[100]:, "DEAD"] = np.nan
    val = pd.DataFrame({"A": 1.0, "DEAD": 5.0}, index=idx); val.loc[idx[100]:, "DEAD"] = np.nan
    u = PITUniverse(close, val)
    assert u.at(idx[100], n=1) == ["DEAD"]                 # was the biggest and tradable before it vanished
    assert "DEAD" not in u.at(idx[149], n=5)

def test_tax_rules():
    t = Tax()
    assert tax_for_year([(100000, False)], t) == 100000 * 0.20 * 1.04
    assert tax_for_year([(100000, True)], t) == 0.0                              # under the exemption
    assert abs(tax_for_year([(225000, True)], t) - 100000 * 0.125 * 1.04) < 1e-6
    assert tax_for_year([(-50000, False), (100000, True)], t) == 0.0            # ST loss offsets LT gain (50k < exemption anyway)
    assert tax_for_year([(-10, True)], t) == 0.0
    assert tax_for_year([(100000, False)], Tax(enabled=False)) == 0.0

def test_costs_scale_with_k():
    assert Costs(k=2).order("SELL", 100000) > Costs(k=1).order("SELL", 100000) * 1.9

def test_rotation_buys_winner_and_cash_filter():
    idx = pd.bdate_range("2018-01-01", periods=700)
    rng = np.random.default_rng(0)
    px = pd.DataFrame({"UP": 100 * np.exp(np.cumsum(np.full(700, 0.001))), "DN": 100 * np.exp(np.cumsum(np.full(700, -0.001)))}, index=idx)
    bench = pd.Series(np.linspace(100, 200, 700), index=idx)
    cfg = RotCfg(top_n=1, lookback=100, skip=5, capital=100000, tax=Tax(enabled=False), universe_n=2)
    r = run_rotation(px, lambda d: ["UP", "DN"], bench, cfg, start=idx[150])
    assert r.stats["cagr_pct"] > 0 and r.log[-1]["hold"] == ["UP"]
    down = pd.Series(np.linspace(200, 100, 700), index=idx)                       # benchmark below its EMA -> cash
    r2 = run_rotation(px, lambda d: ["UP", "DN"], down, cfg, start=idx[150])
    assert r2.log[-1]["hold"] == []

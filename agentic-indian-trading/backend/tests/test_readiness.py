from datetime import datetime
from zoneinfo import ZoneInfo
import numpy as np, pandas as pd
from app.desk import globalcues as G, readiness as R

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 14, 11, 0, tzinfo=IST)


def deep(states, m3=0.0, rsi=55, adx=25, atr=40):
    return {"tfs": [{"tf": t, "state": s, "rsi": rsi, "adx": adx, "atr": atr} for t, s in zip(("5m", "10m", "15m", "1h", "daily"), states)],
            "last3_move_pct": m3, "price": 25850.0, "day_high": 25990.0, "day_low": 25700.0}


def run(direction="DOWN", instrument="future", states=("BEAR",) * 5, desk_over=None, glob=None, news=None, iv=None, analysis=None, stop=3500.0, **kw):
    desk = {"status": "ACTIVE", "plan_ok": True, "bias": "BEARISH", "event_risk": False, "levels": {"s1": 25500.0, "day_low": 25700.0, "or_low": 25886.0, "prev_low": 25600.0}}
    desk.update(desk_over or {})
    return R.evaluate(direction=direction, instrument=instrument, index="NIFTY", now=kw.get("now", NOW), desk=desk, deep=kw.get("deep") or deep(states),
                      glob=glob if glob is not None else {"ok_count": 12, "bias": "BEARISH", "score": -3, "strong": False},
                      news=news if news is not None else {"RELIANCE": {"risk": "NONE", "sentiment": 0}}, iv=iv, analysis=analysis or {"entry_cost": 300, "reward_risk": 1.5, "days_to_expiry": 5}, stop_rs=stop)


def status_of(rep, name):
    return next(c["status"] for c in rep["checks"] if c["check"] == name)


def test_clean_aligned_bearish_trade_is_go():
    rep = run()
    assert rep["verdict"] == "GO" and rep["fails"] == 0, rep["headline"]


def test_blocks_while_desk_observing_outside_window_and_on_events():
    assert run(desk_over={"status": "OBSERVING", "plan_ok": False})["verdict"] == "NO"
    assert run(now=datetime(2026, 12, 14, 9, 30, tzinfo=IST))["verdict"] == "NO"
    assert run(now=datetime(2026, 12, 14, 14, 30, tzinfo=IST))["verdict"] == "NO"
    assert status_of(run(desk_over={"event_risk": True}), "Event risk") == "FAIL"


def test_direction_against_desk_or_timeframes_is_refused():
    assert status_of(run(direction="UP", states=("BULL",) * 5), "Desk bias") == "FAIL"            # long against a BEARISH desk
    r = run(states=("BULL", "BULL", "MIXED", "BULL", "BULL"))                                       # bearish trade into bullish charts
    assert status_of(r, "Timeframe alignment") == "FAIL" and r["verdict"] == "NO"


def test_momentum_global_news_and_cost_checks():
    assert status_of(run(deep=deep(("BEAR",) * 5, m3=0.12)), "Momentum") == "FAIL"                  # short while the last bars rise
    assert status_of(run(deep=deep(("BEAR",) * 5, rsi=20)), "Momentum") == "WARN"                    # chasing an oversold move
    g = {"ok_count": 12, "bias": "BULLISH", "score": 5, "strong": True}
    assert status_of(run(glob=g), "Global markets") == "WARN"          # warning only: the replay showed blocking on it cost profit
    assert status_of(run(news={"HDFCBANK": {"risk": "HIGH", "sentiment": -3}}), "Heavyweight news") == "FAIL"
    assert status_of(run(analysis={"entry_cost": 1100, "reward_risk": 1.5}), "Cost of entry") == "FAIL"   # the futures lesson: ~Rs 1.1k cost vs Rs 3.5k stop
    assert status_of(run(analysis={"entry_cost": 600, "reward_risk": 1.5}), "Cost of entry") == "WARN"


def test_volatility_fit_and_many_warnings_wait():
    assert status_of(run(instrument="long_premium", iv={"available": True, "percentile": 90}), "Option volatility") == "WARN"
    assert status_of(run(instrument="spread_credit", direction="NEUTRAL", iv={"available": True, "percentile": 10}), "Option volatility") == "WARN"
    r = run(states=("BEAR", "BEAR", "MIXED", "BEAR", "BEAR"), desk_over={"bias": "NEUTRAL"}, glob={"ok_count": 12, "bias": "BULLISH", "score": 2, "strong": False},
            analysis={"entry_cost": 600, "reward_risk": 0.6, "days_to_expiry": 0.5}, instrument="long_premium")
    assert r["fails"] == 0 and r["warns"] >= 3 and r["verdict"] == "WAIT"


def test_direction_and_instrument_inference():
    assert R.direction_of({"greeks": {"delta": -65.0}}, [{"lots": 1}]) == "DOWN"
    assert R.direction_of({"greeks": {"delta": 2.0}}, [{"lots": 2}, {"lots": 2}]) == "NEUTRAL"
    assert R.instrument_of([{"kind": "FUT", "side": "SELL", "strike": 0}]) == "future"
    assert R.instrument_of([{"kind": "PE", "side": "BUY", "strike": 25850}, {"kind": "PE", "side": "SELL", "strike": 25700}]) == "spread_debit"
    assert R.instrument_of([{"kind": "CE", "side": "SELL", "strike": 25900}, {"kind": "CE", "side": "BUY", "strike": 26050}]) == "spread_credit"


def test_deep_technicals_reads_a_downtrend():
    idx = pd.date_range("2026-12-08 09:15", periods=420, freq="5min", tz=IST)
    idx = idx[(idx.time >= pd.Timestamp("09:15").time()) & (idx.time <= pd.Timestamp("15:25").time())]
    px = 26000 - np.arange(len(idx)) * 1.2 + np.sin(np.arange(len(idx)) / 3) * 4
    df = pd.DataFrame({"open": px + 1, "high": px + 3, "low": px - 3, "close": px, "volume": 1000.0}, index=idx)
    daily = pd.DataFrame({"open": np.linspace(27000, 25900, 250), "high": np.linspace(27050, 25950, 250), "low": np.linspace(26950, 25850, 250),
                          "close": np.linspace(27000, 25900, 250), "volume": 1.0}, index=pd.date_range("2026-01-01", periods=250, freq="B"))
    d = R.deep_technicals(df, daily)
    states = {t["tf"]: t["state"] for t in d["tfs"]}
    assert states["5m"] == "BEAR" and states["15m"] == "BEAR" and states["daily"] == "BEAR", states
    assert d["last3_move_pct"] < 0


def test_global_cues_scoring_and_fetch_resilience():
    def hist(t):
        base = {"^GSPC": 1.2, "^IXIC": 1.6, "^DJI": 0.9, "^N225": 1.0, "^HSI": 0.8, "000001.SS": 0.5, "^FTSE": 0.4, "^GDAXI": 0.6,
                "^TNX": -2.5, "BZ=F": -2.0, "INR=X": -0.4, "DX-Y.NYB": -0.2, "GC=F": 0.0}[t]
        return pd.Series([100.0, 100.0 * (1 + base / 100)], index=pd.date_range("2026-12-10", periods=2))
    g = G.fetch(hist)
    assert g["bias"] == "BULLISH" and g["strong"] and g["ok_count"] == 13 and g["score"] >= 4
    def broken(t): raise RuntimeError("down")
    b = G.fetch(broken)
    assert b["ok_count"] == 0 and b["bias"] == "NEUTRAL"


def test_gate_blocks_manual_and_strategy_entries_unless_forced(tmp_path, monkeypatch):
    from app.options.paper import OptionsPaper
    import app.options.paper as P
    monkeypatch.setattr(P, "STATE_FILE", str(tmp_path / "o.json"), raising=False)
    idx = pd.date_range("2026-12-14 09:15", periods=30, freq="5min", tz=IST)
    df = pd.DataFrame({"open": 25900.0, "high": 25910.0, "low": 25890.0, "close": 25900.0, "volume": 1.0}, index=idx)
    o = OptionsPaper(lambda: 15.0, lambda n: df, lambda n: 25900.0, cfg={"capital_rs": 500000, "max_trades_per_day": 9, "daily_loss_rs": 99999, "max_loss_rs": 5000})
    o.state = {"positions": [], "packages": [], "closed": [], "day": {"date": "", "trades": 0, "pnl": 0.0}, "log": []}
    o._save = lambda: None
    verdict = {"v": "NO"}
    o.readiness_fn = lambda *a: {"verdict": verdict["v"], "headline": f"{verdict['v']}: test", "checks": [], "fails": 1, "warns": 0, "passes": 0}
    t = datetime(2026, 12, 14, 11, 0, tzinfo=IST)
    r = o.manual_entry("NIFTY", "PE", None, "t", t, side="BUY", lots=1)
    assert not r["ok"] and "Research gate" in r["why"] and not o.state["positions"]
    legs = [{"kind": "FUT", "side": "SELL", "lots": 1, "strike": 0}]
    s = o.strategy_place("NIFTY", legs, "t", t, "short_future")
    assert not s["ok"] and "Research gate" in s["why"] and not o.state["packages"]
    r = o.manual_entry("NIFTY", "PE", None, "t", t, side="BUY", lots=1, force=True)       # explicit owner override
    assert r["ok"] and any("OWNER OVERRIDE" in l for l in o.log)
    verdict["v"] = "GO"
    assert o.manual_entry("BANKNIFTY", "CE", None, "t", t, side="BUY", lots=1)["ok"]


def test_room_to_run_wording():
    d = deep(("BEAR",) * 5); d["price"] = 25700.0                      # sitting on the day low
    r = run(deep=d)
    c = next(c for c in r["checks"] if c["check"] == "Room to run")
    assert c["status"] == "WARN" and "right at the next support" in c["why"] and "only 0 points" not in c["why"]
    d["price"] = 25710.0
    c = next(c for c in run(deep=d)["checks"] if c["check"] == "Room to run")
    assert "only 10 points to the next support" in c["why"]

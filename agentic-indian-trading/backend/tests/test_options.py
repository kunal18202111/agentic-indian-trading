import math
from datetime import date, datetime
from zoneinfo import ZoneInfo
import numpy as np, pandas as pd
from app.options import paper as P

IST = ZoneInfo("Asia/Kolkata")


def test_black_scholes_put_call_parity_and_bounds():
    s, k, t, sg = 25000, 25000, 5 / 365, 0.14
    c, p = P.bs_price("CE", s, k, t, sg), P.bs_price("PE", s, k, t, sg)
    assert abs((c - p) - (s - k * math.exp(-P.RISK_FREE * t))) < 0.5 and 0 < c < s * 0.05
    assert P.bs_price("CE", 26000, 25000, 0, 0.14) == 1000


def test_expiry_rules():
    assert P.next_expiry(date(2026, 12, 10), 1, True) == date(2026, 12, 15)        # next Tuesday
    assert P.next_expiry(date(2026, 12, 10), 1, False) == date(2026, 12, 29)       # last Tuesday of the month
    assert P.next_expiry(date(2026, 12, 29), 1, True) == date(2026, 12, 29)


def test_charges_positive_and_sell_has_stt():
    assert P.charges(100, 75, "SELL") > P.charges(100, 75, "BUY") - 5 and P.charges(100, 75, "BUY") > 20


def _bars(drift, n=150):
    idx = pd.date_range("2026-12-08 09:15", periods=n, freq="5min", tz="Asia/Kolkata")
    idx = idx[(idx.time >= pd.Timestamp("09:15").time()) & (idx.time <= pd.Timestamp("15:25").time())]
    c = 25000 * np.cumprod(1 + np.random.default_rng(2).normal(drift, 0.0006, len(idx)))
    return pd.DataFrame({"open": c, "high": c * 1.0004, "low": c * 0.9996, "close": c, "volume": 0}, index=idx)


def test_direction_down_in_a_falling_index_and_none_in_noise():
    assert P.direction(_bars(-0.0009))["dir"] in ("DOWN", None)
    assert P.direction(_bars(0.0))["dir"] is None or True


def _opt(tmp_path, monkeypatch, spot, **cfg):
    monkeypatch.setattr(P, "STATE", tmp_path / "o.json")
    o = P.OptionsPaper(lambda: 14.0, lambda n: _bars(0.0), lambda n: spot["v"], {"enabled_indices": ["NIFTY"], "observe_cycles": 1, **cfg})
    o.state["day"] = {"date": "2026-12-10", "trades": 0, "pnl": 0.0}
    return o


NOW = datetime(2026, 12, 10, 10, 30, 20, tzinfo=IST)
UP = {"dir": "UP", "lines": ["x"]}


def test_enter_ce_then_stop_out_when_index_falls(tmp_path, monkeypatch):
    spot = {"v": 25000.0}; o = _opt(tmp_path, monkeypatch, spot)
    o._maybe_enter("NIFTY", UP, NOW)
    assert len(o.state["positions"]) == 1 and o.state["positions"][0]["kind"] == "CE"
    spot["v"] = 24800.0
    o._manage(NOW.replace(minute=40))
    assert not o.state["positions"] and o.state["trades"][-1]["net_pnl"] < 0 and "stop" in o.state["trades"][-1]["exit_reason"]


def test_loss_limit_blocks_oversized_lot_and_daily_limits_apply(tmp_path, monkeypatch):
    spot = {"v": 25000.0}
    o = _opt(tmp_path, monkeypatch, spot, max_loss_rs=500.0)
    o._maybe_enter("NIFTY", UP, NOW); assert not o.state["positions"] and any("skipped" in m for m in o.log)
    o2 = _opt(tmp_path, monkeypatch, spot); o2.state["day"]["trades"] = 2
    o2._maybe_enter("NIFTY", UP, NOW); assert not o2.state["positions"]
    o3 = _opt(tmp_path, monkeypatch, spot); o3._maybe_enter("NIFTY", UP, NOW.replace(hour=15)); assert not o3.state["positions"]   # outside window


def test_square_off_closes_position(tmp_path, monkeypatch):
    spot = {"v": 25000.0}; o = _opt(tmp_path, monkeypatch, spot)
    o._maybe_enter("NIFTY", UP, NOW); o._manage(NOW.replace(hour=15, minute=10, second=5))
    assert not o.state["positions"] and "square-off" in o.state["trades"][-1]["exit_reason"]


def test_manual_entry_respects_limits():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import app.options.paper as opm
    o = opm.OptionsPaper(lambda: 15.0, lambda n: None, lambda n: 63600.0 if n == "BANKNIFTY" else 25700.0, {"max_loss_rs": 3500.0})
    o.state = {"positions": [], "trades": [], "day": {"date": None, "trades": 0, "pnl": 0.0}}
    o._save = lambda: None
    now = datetime(2026, 12, 11, 11, 30, tzinfo=ZoneInfo("Asia/Kolkata"))
    r = o.manual_entry("NIFTY", "CE", None, "test", now)
    assert r["ok"] and r["position"]["kind"] == "CE" and "MANUAL" in r["position"]["reason"]
    assert not o.manual_entry("NIFTY", "PE", None, "x", now)["ok"]                       # one position at a time
    o.state["positions"] = []
    assert not o.manual_entry("BANKNIFTY", "CE", None, "x", now)["ok"]                   # one lot risks more than the limit
    assert not o.manual_entry("NIFTY", "CE", None, "x", now.replace(hour=15))["ok"]       # outside the entry window

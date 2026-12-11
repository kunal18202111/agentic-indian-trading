from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from app.desk import plan as dk

IST = ZoneInfo("Asia/Kolkata")


def at(h, m):
    return datetime(2026, 12, 10, h, m, tzinfo=IST)


def bars(drift: float, n_today=8):
    prev = pd.date_range("2026-12-09 09:15", periods=75, freq="5min", tz=IST)
    today = pd.date_range("2026-12-10 09:15", periods=n_today, freq="5min", tz=IST)
    idx = prev.append(today)
    c = np.r_[np.full(75, 100.0), 100.0 + np.cumsum(np.full(n_today, drift))]
    return pd.DataFrame({"open": c, "high": c + 0.1, "low": c - 0.1, "close": c, "volume": 1000.0}, index=idx)


def daily(up=True):
    idx = pd.date_range("2026-01-01", periods=240, freq="B")
    c = np.linspace(80, 100, 240) if up else np.linspace(120, 100, 240)
    return pd.DataFrame({"open": c, "high": c + 1, "low": c - 1, "close": c}, index=idx)


def test_status_windows():
    assert dk.status(at(9, 20)) == "OBSERVING" and dk.status(at(9, 45)) == "ACTIVE" and dk.status(at(16, 0)) == "CLOSED"


def test_bullish_day_scores_bullish_and_bearish_day_bearish():
    up = dk.index_view("NIFTY", bars(+0.25), daily(True), -4.0, 70, 2, at(9, 40))
    dn = dk.index_view("NIFTY", bars(-0.25), daily(False), +4.0, 30, -2, at(9, 40))
    assert up["bias"] == "BULLISH" and dn["bias"] == "BEARISH"
    assert up["score"] > 0 > dn["score"] and all(isinstance(r, str) for r in up["reasons"])


def test_option_plan_flags_contracts_that_exceed_the_risk_limit():
    v = dk.index_view("BANKNIFTY", bars(0.0), daily(True), 0.0, 50, 0, at(9, 40))
    p = dk.option_plan(v, 63600.0, 15.0, at(9, 40), 3500.0, 25.0)
    assert not p["tradable_within_risk_limit"] and "limit" in p["note"]
    n = dk.option_plan(dk.index_view("NIFTY", bars(0.0), daily(True), 0.0, 50, 0, at(9, 40)), 25700.0, 15.0, at(9, 40), 3500.0, 25.0)
    assert n["tradable_within_risk_limit"] and n["call_trigger"]["above"] >= n["put_trigger"]["below"]


def _desk(bias, event=False, status_date="2026-12-10"):
    d = dk.Desk(lambda n: None, lambda n: None, lambda: (15, 0), lambda: None, lambda s: {}, lambda: [])
    d.plan = {"date": status_date, "event_risk": event, "market": {"bias": bias}, "indices": {"NIFTY": {"bias": bias}}}
    return d


def test_desk_gate_blocks_opposite_direction_observation_and_events():
    assert dk.Desk.allows(_desk("BEARISH"), "UP", "option", at(10, 30))[0] is False
    assert dk.Desk.allows(_desk("BEARISH"), "DOWN", "option", at(10, 30))[0] is True
    assert dk.Desk.allows(_desk("BULLISH"), "DOWN", "stock", at(10, 30))[0] is False
    assert dk.Desk.allows(_desk("NEUTRAL"), "UP", "stock", at(10, 30))[0] is True
    assert dk.Desk.allows(_desk("BULLISH"), "UP", "stock", at(9, 30))[0] is False        # still observing
    assert dk.Desk.allows(_desk("BULLISH", event=True), "UP", "stock", at(10, 30))[0] is False
    assert dk.Desk.allows(_desk("BULLISH", status_date="2026-12-09"), "UP", "stock", at(10, 30))[0] is False   # no plan today: fail closed


def test_narrative_survives_a_failed_index_view_and_stale_plan_blocks_entries():
    plan = {"status": "ACTIVE", "as_of": at(10, 0).isoformat(), "market": {"bias": "NEUTRAL", "score": 0},
            "indices": {"NIFTY": {"error": "KeyError: x", "bias": "NEUTRAL", "score": 0, "reasons": []}}, "options": {}, "stocks": [], "event_risk": False}
    assert "unavailable" in dk.narrative(plan)
    d = _desk("NEUTRAL"); d.plan["as_of"] = at(10, 0).isoformat()
    ok, why = dk.Desk.allows(d, "UP", "stock", at(10, 30))
    assert not ok and "15 minutes old" in why
    d.plan["as_of"] = at(10, 25).isoformat()
    assert dk.Desk.allows(d, "UP", "stock", at(10, 30))[0]

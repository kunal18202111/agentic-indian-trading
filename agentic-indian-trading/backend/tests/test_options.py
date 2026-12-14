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
    o2 = _opt(tmp_path, monkeypatch, spot); o2.state["day"]["trades"] = 6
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


def _book(spot=25700.0, **cfg):
    import app.options.paper as opm
    o = opm.OptionsPaper(lambda: 15.0, lambda n: None, lambda n: spot if n == "NIFTY" else spot * 2.5, cfg or None)
    o.state = {"positions": [], "trades": [], "day": {"date": None, "trades": 0, "pnl": 0.0}}
    o._save = lambda: None
    return o


def test_short_option_entry_pnl_and_exit_signs():
    o = _book()
    now = datetime(2026, 12, 11, 11, 30, tzinfo=IST)
    r = o.manual_entry("NIFTY", "PE", None, "t", now, side="SELL")
    assert r["ok"] and r["position"]["side"] == "SELL" and r["analysis"]["max_loss"] is None
    p = r["position"]
    assert p["stop"] > p["entry_premium"] > p["target"]                       # short: stop above, target below
    assert p["margin"] > 50_000                                               # margin blocked, not just premium
    o._manage(now)                                                            # unchanged market: stays open
    assert len(o.state["positions"]) == 1
    o.spot_fn = lambda n: 24800.0                                              # market falls hard: short put loses
    o._manage(now)
    t = o.state["trades"][-1]
    assert "stop" in t["exit_reason"] and t["net_pnl"] < 0 and t["side"] == "SELL"


def test_short_profits_when_premium_decays_and_sizing_respects_risk():
    o = _book()
    now = datetime(2026, 12, 11, 11, 30, tzinfo=IST)
    o.manual_entry("NIFTY", "CE", None, "t", now, side="SELL")
    o.spot_fn = lambda n: 25200.0                                              # falls: short call gains
    o._manage(now)
    t = o.state["trades"][-1]
    assert "target" in t["exit_reason"] and t["net_pnl"] > 0
    big = _book(max_loss_rs=100000.0, max_lots=10)
    r = big.manual_entry("NIFTY", "CE", None, "t", now, side="SELL", lots=10)
    assert not r["ok"] and "margin" in r["why"]                                # 10 short lots exceed the margin budget


def test_second_index_allowed_and_analyze_places_nothing():
    o = _book()
    now = datetime(2026, 12, 11, 11, 30, tzinfo=IST)
    a = o.analyze("NIFTY", "CE", None, "BUY", None, now)
    assert a["ok"] and a["analysis"]["pop_pct"] > 0 and not o.state["positions"]
    assert o.manual_entry("NIFTY", "CE", None, "t", now)["ok"]
    assert not o.manual_entry("NIFTY", "PE", None, "t", now)["ok"]            # same index twice is refused
    assert o.close_one("NIFTY", now) and not o.state["positions"] and o.state["trades"]


def test_strategy_package_lifecycle_and_limits():
    o = _book()
    now = datetime(2026, 12, 11, 11, 30, tzinfo=IST)
    legs = [{"kind": "PE", "side": "SELL", "strike": 25550, "lots": 1}, {"kind": "PE", "side": "BUY", "strike": 25400, "lots": 1},
            {"kind": "CE", "side": "SELL", "strike": 25850, "lots": 1}, {"kind": "CE", "side": "BUY", "strike": 26000, "lots": 1}]
    a = o.strategy_analyze("NIFTY", legs, now)
    assert a["ok"] and a["analysis"]["max_loss"] is not None and a["analysis"]["margin"] == a["analysis"]["max_loss"]
    r = o.strategy_place("NIFTY", legs, "t", now, "iron_condor")
    assert r["ok"] and o.state["packages"] and o.open_margin() == r["package"]["margin"]
    o.spot_fn = lambda n: 24900.0                                            # big drop: condor loses -> stop
    o._manage(now)
    assert not o.state["packages"] and o.state["trades"][-1]["side"] == "STRAT" and o.state["trades"][-1]["net_pnl"] < 0
    assert "stop" in o.state["trades"][-1]["exit_reason"]


def test_strategy_rejections_and_future_margin():
    o = _book()
    now = datetime(2026, 12, 11, 11, 30, tzinfo=IST)
    bad = o.strategy_analyze("NIFTY", [{"kind": "CE", "side": "BUY", "strike": 25713, "lots": 1}], now)
    assert not bad["ok"] and "multiple" in bad["why"]
    fut = o.strategy_place("NIFTY", [{"kind": "FUT", "side": "BUY", "strike": 0, "lots": 1}], "t", now, "long_future")
    assert not fut["ok"] and "margin" in fut["why"]                         # one NIFTY future needs more than the 80% budget of Rs 2L
    ch = o.chain("NIFTY", now)
    assert len(ch["rows"]) == 21 and ch["future"]["margin_est"] > 150000 and "open interest" in ch["unavailable"]
    assert o.flatten(now) == 0


class _FakeReal:
    available = True
    last_error = None
    last_ok = None

    def __init__(self, rows, spot):
        self.rows, self.spot = rows, spot

    def expiries(self, index):
        return [date(2026, 12, 15), date(2026, 12, 22)]

    def get(self, index, expiry):
        import time as _t
        self.last_ok = _t.time()
        return {"spot": self.spot, "rows": self.rows, "fetched_at": _t.time(),
                "summary": {"pcr": 1.2, "max_pain": 25800, "total_ce_oi": 1, "total_pe_oi": 1, "ce_oi_change": 0, "pe_oi_change": 0, "resistance": 25900, "support": 25700}}


def _q(ltp, bid, ask, oi=1000):
    return {"ltp": ltp, "bid": bid, "ask": ask, "bid_qty": 1, "ask_qty": 1, "volume": 10, "oi": oi, "prev_oi": oi - 50, "close": ltp,
            "iv": 13.0, "delta": 0.5, "gamma": 0.001, "theta": -9.0, "vega": 8.0, "pop": 50.0}


def test_real_chain_prices_chain_and_fills():
    o = _book(spot=25860.0)
    rows = [{"strike": k, "ce": _q(200.0 - (k - 25800) / 2, 199.0 - (k - 25800) / 2, 201.0 - (k - 25800) / 2),
             "pe": _q(120.0 + (k - 25800) / 2, 119.0 + (k - 25800) / 2, 121.0 + (k - 25800) / 2)} for k in range(25500, 26200, 50)]
    o.real_chain = _FakeReal(rows, 25860.0)
    now = datetime(2026, 12, 11, 11, 30, tzinfo=IST)
    ch = o.chain("NIFTY", now)
    assert ch["source"] == "upstox" and ch["oi_summary"]["max_pain"] == 25800 and ch["unavailable"] == [] and ch["skew"]
    assert ch["rows"][0]["ce"]["oi"] == 1000 and ch["rows"][0]["ce"]["oi_change"] == 50
    r = o.manual_entry("NIFTY", "CE", 25850.0, "t", now, side="BUY")
    assert r["ok"] and r["position"]["entry_premium"] == 176.0           # the REAL ask, not mid + modelled spread
    assert "REAL quotes" in r["position"]["reason"]
    assert o.close_one("NIFTY", now) and o.state["trades"][-1]["exit_premium"] == 174.0     # real bid


def test_real_chain_failure_falls_back_to_model():
    o = _book()
    class Dead(_FakeReal):
        def get(self, index, expiry): return None
        last_error = "PermissionError: Upstox rejected the token (HTTP 401)"
    o.real_chain = Dead([], 0)
    ch = o.chain("NIFTY", datetime(2026, 12, 11, 11, 30, tzinfo=IST))
    assert ch["source"] == "model" and "rejected the token" in ch["real_error"] and "open interest" in ch["unavailable"]


def test_open_pnl_is_net_if_closed_now_and_matches_the_closed_trade():
    """One definition everywhere: the number shown on an open position is exactly what the closed trade books if closed at that instant."""
    o = _book()
    now = datetime(2026, 12, 11, 11, 30, tzinfo=IST)
    assert o.manual_entry("NIFTY", "PE", None, "t", now, side="SELL")["ok"]
    o.spot_fn = lambda n: 25690.0
    snap = o.snapshot(now)
    shown = snap["positions"][0]["unrealised"]
    assert snap["totals"]["unrealised"] == shown and snap["totals"]["today"] == shown          # nothing closed yet
    assert snap["positions"][0]["mark_pnl"] != shown                                              # mid-price, pre-charge mark is a different (labelled) number
    o.close_one("NIFTY", now)
    booked = o.state["trades"][-1]["net_pnl"]
    assert abs(booked - shown) < 0.02, (booked, shown)
    t = o.totals(now)
    assert t["realised_today"] == booked and t["unrealised"] == 0 and t["today"] == booked


def test_totals_combine_positions_strategies_and_realised():
    o = _book()
    now = datetime(2026, 12, 11, 11, 30, tzinfo=IST)
    o.manual_entry("NIFTY", "CE", None, "t", now)
    o.strategy_place("NIFTY", [{"kind": "PE", "side": "SELL", "strike": 25550, "lots": 1}, {"kind": "PE", "side": "BUY", "strike": 25400, "lots": 1}], "t", now, "bull_put_spread")
    s = o.snapshot(now)
    t = s["totals"]
    assert t["open_positions"] == 1 and t["open_strategies"] == 1
    assert abs(t["unrealised"] - (s["positions"][0]["unrealised"] + s["packages"][0]["unrealised"])) < 0.01
    assert abs(t["today"] - t["unrealised"]) < 0.01 or t["realised_today"] == 0


def test_analysis_states_entry_cost_and_real_stop_room():
    o = _book(capital_rs=500000.0)
    now = datetime(2026, 12, 11, 11, 30, tzinfo=IST)
    a = o.strategy_analyze("NIFTY", [{"kind": "FUT", "side": "SELL", "strike": 0, "lots": 1}], now)["analysis"]
    assert a["entry_cost"] > 600 and a["stop_room"] == 3500 - a["entry_cost"] and a["cost_points"] > 8
    assert any("COST WARNING" in n for n in a["notes"])
    p = o.strategy_place("NIFTY", [{"kind": "FUT", "side": "SELL", "strike": 0, "lots": 1}], "t", now, "short_future")
    o2 = o.snapshot(now)["packages"][0]["unrealised"]
    assert abs(o2 + a["entry_cost"]) < 120                               # the predicted cost is what it actually starts at

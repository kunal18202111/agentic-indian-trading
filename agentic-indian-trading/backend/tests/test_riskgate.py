import math
from dataclasses import replace
from datetime import datetime, timedelta, time as dtime
from zoneinfo import ZoneInfo

import pytest

from app.optionsagent.riskgate import RateLimiter, RiskGate, RiskLimits, Snapshot
from app.optionsagent.structure import Leg, Plan

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 9, 11, 3, tzinfo=IST)               # Wednesday
CAP = 1_500_000.0                                            # a capital at which one NIFTY lot fits the budget


def plan(**kw):
    p = Plan("LONG_OPTION", "NIFTY", "2026-12-16", 7, "UP", [Leg("NIFTY26DEC24000CE", "BUY", "CE", 24000, 100.0, 0.55)], 65, lots=1,
             max_loss_per_lot=13_800.0, rr_after_costs=1.9, entry_net=100.0, stop_net=70.0, target_net=160.0)
    for k, v in kw.items(): setattr(p, k, v)
    return p


def snap(**kw):
    base = dict(now=NOW, live=False, equity=CAP, quote_ts=NOW - timedelta(seconds=1), spot_ts=NOW - timedelta(seconds=1), open_positions=[],
                todays_closed=[], kill_engaged=False, executor_halted=None, uncertain_orders=0, freeze_qty=1755, price_band=(0.05, 500.0),
                underlying_move_pct=0.3, circuit_band_pct=None, is_expiry_day=False, data_ok=True)
    base.update(kw); return Snapshot(**base)


def gate(**kw):
    return RiskGate(RiskLimits(capital=CAP, **kw))


def rejected(g, p=None, **kw):
    d = g.decide(p or plan(), snap(**kw))
    assert not d.approved, d.reasons
    return " | ".join(d.reasons)


def test_clean_paper_entry_is_approved_without_confirmation():
    d = gate().decide(plan(), snap())
    assert d.approved and not d.needs_confirmation


@pytest.mark.parametrize("field,val", [("equity", None), ("quote_ts", None), ("spot_ts", None), ("freeze_qty", None), ("is_expiry_day", None),
                                       ("data_ok", None), ("kill_engaged", None), ("uncertain_orders", None)])
def test_any_unknown_input_is_a_rejection(field, val):
    rejected(gate(), **{field: val})


def test_non_finite_or_nonpositive_equity_and_dirty_data_reject():
    assert "equity" in rejected(gate(), equity=float("nan"))
    rejected(gate(), equity=0.0); rejected(gate(), data_ok=False)


def test_kill_switch_executor_halt_and_uncertain_orders_freeze_entries():
    assert "kill" in rejected(gate(), kill_engaged=True)
    assert "execution halted" in rejected(gate(), executor_halted="position mismatch")
    assert "uncertain" in rejected(gate(), uncertain_orders=1)


def test_stale_quotes_live_5s_vs_paper_90s():
    old = NOW - timedelta(seconds=30)
    assert "age" in rejected(gate(), live=True, quote_ts=old, price_band=(0.05, 500))
    assert gate().decide(plan(), snap(quote_ts=old)).approved                  # paper tolerates it
    assert "age" in rejected(gate(), spot_ts=NOW - timedelta(seconds=200))
    assert "age" in rejected(gate(), quote_ts=NOW + timedelta(seconds=30))     # future timestamp is also wrong


def test_entry_window_and_expiry_day():
    assert "entry window" in rejected(gate(), now=NOW.replace(hour=9, minute=20), quote_ts=NOW.replace(hour=9, minute=20), spot_ts=NOW.replace(hour=9, minute=20))
    late = NOW.replace(hour=14, minute=45)
    assert "entry window" in rejected(gate(), now=late, quote_ts=late, spot_ts=late)
    assert "expiry day" in rejected(gate(), is_expiry_day=True)


def test_position_trade_count_underlying_correlation_and_premium_caps():
    open1 = [{"underlying": "NIFTY", "max_loss": 5000}]
    assert "already positioned" in rejected(gate(), open_positions=open1)
    assert "correlated" in rejected(gate(), p=plan(underlying="BANKNIFTY"), open_positions=open1)
    two = [{"underlying": "RELIANCE", "max_loss": 100}, {"underlying": "TCS", "max_loss": 100}]
    assert "max open positions" in rejected(gate(), open_positions=two)
    done = [{"underlying": "X", "pnl": 10, "closed_at": NOW - timedelta(hours=2)}] * 3
    assert "max trades per day" in rejected(gate(), todays_closed=done)
    big = [{"underlying": "RELIANCE", "max_loss": 40_000}]
    assert "total worst-case" in rejected(gate(), open_positions=big)


def test_discipline_cooldown_and_loss_streak_apply():
    t = lambda pnl, m: {"underlying": "NIFTY", "pnl": pnl, "closed_at": NOW - timedelta(minutes=m)}
    assert "cooling off" in rejected(gate(), todays_closed=[t(-500, 10)])
    assert "consecutive" in rejected(gate(), p=plan(underlying="TCS"), todays_closed=[t(-1, 200), t(-1, 100)])


def test_plan_sanity_rechecks_the_sizer():
    assert "hard ceiling" in rejected(gate(), p=plan(max_loss_per_lot=40_000.0))
    assert "lots" in rejected(gate(), p=plan(lots=2))
    assert "reward:risk" in rejected(gate(), p=plan(rr_after_costs=1.2))
    assert "freeze" in rejected(gate(), freeze_qty=60)


def test_naked_short_is_vetoed_and_defined_risk_spreads_are_allowed():
    naked = plan(structure="NAKED", legs=[Leg("NIFTY26DEC24000PE", "SELL", "PE", 24000, 100.0, -0.5)])
    assert "naked" in rejected(gate(), p=naked)
    ok = plan(structure="CREDIT_SPREAD", legs=[Leg("NIFTY26DEC23900PE", "BUY", "PE", 23900, 40.0), Leg("NIFTY26DEC24000PE", "SELL", "PE", 24000, 100.0)])
    assert gate().decide(ok, snap()).approved
    bear_put = plan(structure="DEBIT_SPREAD", legs=[Leg("NIFTY26DEC24100PE", "BUY", "PE", 24100, 150.0), Leg("NIFTY26DEC24000PE", "SELL", "PE", 24000, 100.0)])
    assert gate().decide(bear_put, snap()).approved          # long put at the higher strike fully covers the short put: defined risk
    wrong_kind = plan(legs=[Leg("NIFTY26DEC24100CE", "BUY", "CE", 24100, 150.0), Leg("NIFTY26DEC24000PE", "SELL", "PE", 24000, 100.0)])
    assert "naked" in rejected(gate(), p=wrong_kind)          # a call does not cover a short put


def test_price_band_circuit_and_live_requires_band():
    assert "price band" in rejected(gate(), price_band=(0.05, 50.0))
    assert "price band unknown" in rejected(gate(), live=True, price_band=None, quote_ts=NOW, spot_ts=NOW)
    assert "circuit" in rejected(gate(), circuit_band_pct=10.0, underlying_move_pct=9.8)
    assert "circuit" in rejected(gate(), circuit_band_pct=10.0, underlying_move_pct=None)
    assert gate().decide(plan(), snap(circuit_band_pct=10.0, underlying_move_pct=2.0)).approved


# ---------- latched halts ----------
def test_daily_weekly_drawdown_halts_latch_and_survive_restart():
    class Mem:
        d = None
        def load(self, default): return self.d or default
        def save(self, v): import json; self.d = json.loads(json.dumps(v, default=str))
    st = Mem()
    g = RiskGate(RiskLimits(capital=CAP), store=st)
    assert g.update_equity(NOW, CAP) is None
    why = g.update_equity(NOW + timedelta(minutes=30), CAP - CAP * 0.021)
    assert why and "DAILY" in why
    g.update_equity(NOW + timedelta(hours=1), CAP)                          # recovery does not clear it
    assert "halted until owner reset" in " ".join(g.decide(plan(), snap()).reasons)
    g2 = RiskGate(RiskLimits(capital=CAP), store=st)                         # restart
    assert not g2.decide(plan(), snap()).approved
    assert not g2.reset("owner", "yes", NOW, CAP) and g2.state["halt"]       # wrong acknowledgement does nothing
    assert g2.reset("owner", "I HAVE REVIEWED THE HALT", NOW, CAP) and g2.decide(plan(), snap()).approved


def test_weekly_and_drawdown_breaches():
    g = gate()
    d0 = NOW
    g.update_equity(d0, CAP)
    for i, drop in enumerate((0.015, 0.03)):                                  # -1.5% day 1 ok; cumulative -3% still under the weekly 4%
        assert g.update_equity(d0 + timedelta(days=i), CAP * (1 - drop)) is None
    why = g.update_equity(d0 + timedelta(days=2), CAP * (1 - 0.041))
    assert why and ("WEEKLY" in why or "DAILY" in why)
    g2 = gate(); g2.update_equity(NOW, CAP); g2.update_equity(NOW + timedelta(days=1), CAP * 1.2)
    why2 = g2.update_equity(NOW + timedelta(days=8), CAP * 1.2 * 0.89)       # -11% from the peak on a new week
    assert why2 and "DRAWDOWN" in why2


def test_reset_reanchors_so_the_same_breach_does_not_instantly_refire():
    g = gate(); g.update_equity(NOW, CAP); g.update_equity(NOW, CAP * 0.97)
    assert g.state["halt"]
    assert g.reset("owner", "I HAVE REVIEWED THE HALT", NOW, CAP * 0.97)
    assert g.update_equity(NOW + timedelta(minutes=1), CAP * 0.969) is None


# ---------- limits can never be raised ----------
def test_limits_are_frozen_and_runtime_tampering_is_detected_and_halts():
    g = gate()
    with pytest.raises(Exception):
        g.limits.max_lots = 5
    object.__setattr__(g.limits, "max_lots", 5)                              # a hostile/buggy write around the freeze
    d = g.decide(plan(lots=3), snap())
    assert not d.approved and "TAMPERED" in d.reasons[0] and g.state["halt"]
    assert not hasattr(g, "set_limits") and not hasattr(g, "raise_limits")


# ---------- rate limit ----------
def test_rate_limiter_spaces_orders_and_never_exceeds_the_cap():
    t = [0.0]; slept = []
    clock = lambda: t[0]
    def sleep(x): slept.append(x); t[0] += x
    r = RateLimiter(per_sec=3, per_min=40)
    stamps = []
    for _ in range(10):
        r.throttle(clock, sleep); stamps.append(t[0])
    assert all(sum(1 for y in stamps if 0 <= x - y < 1.0) <= 3 for x in stamps) and slept
    for _ in range(60):
        r.throttle(clock, sleep)
    assert max(sum(1 for y in r.t if x - y < 60) for x in r.t) <= 40


# ---------- confirmation ----------
def test_live_requires_one_time_expiring_confirmation_bound_to_the_exact_plan():
    g = gate()
    d = g.decide(plan(), snap(live=True))
    assert d.approved and d.needs_confirmation and d.token
    assert not g.confirm(d.token, plan(lots=1, legs=[Leg("NIFTY26DEC24000CE", "BUY", "CE", 24000, 101.0, 0.55)]), "me", NOW)   # different price
    assert not g.confirm(d.token, plan(), "me", NOW)                         # token already consumed by the failed attempt
    d2 = g.decide(plan(), snap(live=True))
    assert g.confirm(d2.token, plan(), "me", NOW + timedelta(seconds=30)) and not g.confirm(d2.token, plan(), "me", NOW)
    d3 = g.decide(plan(), snap(live=True))
    assert not g.confirm(d3.token, plan(), "me", NOW + timedelta(seconds=500))                                              # expired


def test_autonomous_flag_is_the_only_way_to_skip_confirmation():
    a = RiskGate(RiskLimits(capital=CAP, autonomous=True)).decide(plan(), snap(live=True))
    assert a.approved and not a.needs_confirmation

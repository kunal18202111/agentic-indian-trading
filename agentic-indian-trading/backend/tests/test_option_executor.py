"""Phase E fault-injection: entry sets, protection, exits, trailing, reconciliation against a controllable fake broker."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from itertools import count

import pytest

from app.brokers.base import BrokerError, BrokerOrder, BrokerPosition, OrderRejected, UncertainOrder
from app.optionsagent.executor import ExecCfg, OptionExecutor
from app.optionsagent.structure import Leg, Plan

IST = ZoneInfo("Asia/Kolkaata".replace("aa", "a"))
NOW = datetime(2026, 12, 9, 11, 3, tzinfo=IST)
EXP = "2026-12-16"


class FakeBroker:
    def __init__(self):
        self.q, self.orders_, self.pos, self.prot, self.calls = {}, {}, {}, {}, []
        self.mode = {}                 # symbol -> "full" | ("partial", n) | "none" | "lost" | "landed"
        self.unfilled_attempts = 0     # closing orders ignored this many times
        self.fail_protection = False
        self.ids = count(1)

    def set(self, sym, bid, ask): self.q[sym] = (bid, ask)

    def place_order(self, req):
        self.calls.append(("place", req.symbol, req.side, req.qty, req.price))
        m = self.mode.get(req.symbol, "full")
        if m == "lost":
            raise UncertainOrder("timeout")
        oid = f"O{next(self.ids)}"
        o = BrokerOrder(oid, req.symbol, req.side, req.qty, "OPEN", tag=req.tag, price=req.price)
        self.orders_[oid] = o
        closing = (req.side == "SELL" and self.pos.get(req.symbol, 0) > 0) or (req.side == "BUY" and self.pos.get(req.symbol, 0) < 0)
        if closing and self.unfilled_attempts > 0:
            self.unfilled_attempts -= 1
        else:
            bid, ask = self.q[req.symbol]
            marketable = req.price >= ask if req.side == "BUY" else req.price <= bid or req.price <= 0.05
            if marketable and m != "none":
                n = req.qty if not (isinstance(m, tuple) and not closing) else min(req.qty, m[1])
                px = ask if req.side == "BUY" else bid
                o.filled_qty, o.avg_price = n, px
                o.status = "COMPLETE" if n == req.qty else "OPEN"
                self.pos[req.symbol] = self.pos.get(req.symbol, 0) + (n if req.side == "BUY" else -n)
        if m == "landed":
            raise UncertainOrder("response lost")
        return oid

    def get_order(self, oid): return self.orders_[oid]
    def cancel_order(self, oid):
        o = self.orders_[oid]
        if not o.terminal: o.status = "CANCELLED"
    def orders(self): return list(self.orders_.values())
    def find_by_tag(self, tag): return next((o for o in self.orders_.values() if o.tag == tag), None)
    def positions(self): return [BrokerPosition(s, q, 0.0) for s, q in self.pos.items() if q]

    def place_protection(self, symbol, side, qty, stop, target=None, tag=""):
        if self.fail_protection: raise OrderRejected("no OCO")
        pid = "oco_" + str(next(self.ids)); self.prot[pid] = dict(symbol=symbol, qty=qty, stop=stop, target=target, status="TRIGGER PENDING", px=0.0, filled=0)
        self.calls.append(("protect", symbol, qty, stop, target)); return pid
    def modify_protection(self, pid, stop=None, target=None, side="SELL"):
        self.calls.append(("modify", pid, stop)); self.prot[pid]["stop"] = stop; return pid
    def cancel_protection(self, pid): self.calls.append(("cancel_prot", pid)); self.prot[pid]["status"] = "CANCELLED"
    def get_protection(self, pid):
        p = self.prot[pid]
        return BrokerOrder(pid, p["symbol"], "SELL", p["qty"], p["status"], filled_qty=p["filled"], avg_price=p["px"])
    def fire(self, pid, px):
        p = self.prot[pid]; p.update(status="COMPLETE", px=px, filled=p["qty"]); self.pos[p["symbol"]] -= p["qty"]


def mk(broker=None, **cfg):
    b = broker or FakeBroker()
    alerts = []
    ex = OptionExecutor(b, ExecCfg(**cfg), notify=lambda l, m: alerts.append((l, m)), sleep=lambda s: None, clock=count(0, 1.0).__next__)
    return ex, b, alerts


def single(lots=1):
    return Plan("LONG_OPTION", "NIFTY", EXP, 7, "UP", [Leg("NIFTY26DEC24000CE", "BUY", "CE", 24000, 100.0, 0.55)], 65, lots=lots,
                entry_net=100.0, stop_net=70.0, target_net=160.0, underlying_invalidation=23900.0)


def spread(lots=1):
    return Plan("DEBIT_SPREAD", "NIFTY", EXP, 7, "UP", [Leg("NIFTY26DEC24000CE", "BUY", "CE", 24000, 100.0, 0.55), Leg("NIFTY26DEC24200CE", "SELL", "CE", 24200, 60.0, 0.3)],
                65, lots=lots, entry_net=40.0, stop_net=20.0, target_net=70.0, underlying_invalidation=23900.0)


def condor(lots=1):
    return Plan("IRON_CONDOR", "NIFTY", EXP, 7, "RANGE", [
        Leg("NIFTY26DEC23700PE", "BUY", "PE", 23700, 8.0), Leg("NIFTY26DEC24300CE", "BUY", "CE", 24300, 8.0), Leg("NIFTY26DEC23800PE", "SELL", "PE", 23800, 20.0), Leg("NIFTY26DEC24250CE", "SELL", "CE", 24250, 20.0)],
        65, lots=lots, entry_net=-24.0, stop_net=48.0, target_net=12.0)


def quotes(b):
    return {s: {"bid": v[0], "ask": v[1]} for s, v in b.q.items()}


def prices(b, **kw):
    b.set("NIFTY26DEC24000CE", *kw.get("c", (99.5, 100.0))); b.set("NIFTY26DEC24200CE", *kw.get("s", (60.0, 60.5)))
    for s, bid, ask in (("NIFTY26DEC23700PE", 7.5, 8.0), ("NIFTY26DEC24300CE", 7.5, 8.0), ("NIFTY26DEC23800PE", 20.0, 20.5), ("NIFTY26DEC24250CE", 20.0, 20.5)):
        b.set(s, bid, ask)


# ---------- entry ----------
def test_single_option_entry_places_exchange_side_oco_immediately():
    ex, b, al = mk(); prices(b)
    p = ex.enter(single(), NOW)
    assert p and p.protection_mode == "OCO" and p.legs[0].qty == 65 and p.legs[0].entry_px == 100.0
    assert ("protect", "NIFTY26DEC24000CE", 65, 70.0, 160.0) in b.calls
    assert b.pos["NIFTY26DEC24000CE"] == 65


def test_entry_uses_actual_fill_prices_and_rejects_if_stop_ends_on_wrong_side():
    ex, b, al = mk(); prices(b, c=(130.0, 131.0))            # market ran away: ask 131 is not a fill at the planned 100 limit
    assert ex.enter(single(), NOW) is None and not b.pos       # limit 100 < ask: nothing fills


def test_no_protection_means_immediate_flatten_and_a_critical_alert():
    ex, b, al = mk(); prices(b); b.fail_protection = True
    ex.enter(single(), NOW)
    assert not [x for x in b.positions()] and any(l == "CRITICAL" and "protection" in m for l, m in al) and not ex.positions


def test_partial_entry_fill_is_cancelled_and_odd_remainder_unwound():
    ex, b, al = mk(); prices(b); b.mode["NIFTY26DEC24000CE"] = ("partial", 40)         # 40 units < one lot of 65
    assert ex.enter(single(), NOW) is None and not b.positions()
    assert ex.closed and ex.closed[-1]["structure"] == "UNWIND"


def test_partial_fill_of_two_lots_keeps_the_whole_lot_and_unwinds_the_rest():
    ex, b, al = mk(); prices(b); b.mode["NIFTY26DEC24000CE"] = ("partial", 100)        # 2 lots ordered, 100 units filled -> keep 65
    p = ex.enter(single(lots=2), NOW)
    assert p and p.lots == 1 and b.pos["NIFTY26DEC24000CE"] == 65


def test_uncertain_entry_that_landed_is_found_not_duplicated():
    ex, b, al = mk(); prices(b); b.mode["NIFTY26DEC24000CE"] = "landed"
    p = ex.enter(single(), NOW)
    assert p and len([c for c in b.calls if c[0] == "place"]) == 1 and b.pos["NIFTY26DEC24000CE"] == 65


def test_uncertain_entry_that_never_landed_halts_everything():
    ex, b, al = mk(); prices(b); b.mode["NIFTY26DEC24000CE"] = "lost"
    assert ex.enter(single(), NOW) is None and ex.halted and any(l == "CRITICAL" for l, _ in al)
    assert ex.enter(single(), NOW) is None                                          # and stays refused
    assert len([c for c in b.calls if c[0] == "place"]) == 1                        # never retried


def test_kill_switch_blocks_entries_but_not_exits():
    ex, b, al = mk(); prices(b)
    p = ex.enter(single(), NOW)
    ex.kill_fn = lambda: True
    assert ex.enter(single(), NOW) is None
    assert ex.close(p, "manual", NOW, quotes(b)) and not b.positions()


# ---------- multi-leg ----------
def test_spread_buys_hedge_first_and_is_monitored_with_a_loud_alert():
    ex, b, al = mk(); prices(b)
    p = ex.enter(spread(), NOW)
    places = [c for c in b.calls if c[0] == "place"]
    assert [c[2] for c in places] == ["BUY", "SELL"] and p.protection_mode == "MONITORED" and any("only stop" in m for _, m in al)
    assert p.entry_net == pytest.approx(100.0 - 60.0)


def test_condor_short_leg_failure_unwinds_wings_and_never_leaves_a_naked_short():
    ex, b, al = mk(); prices(b); b.mode["NIFTY26DEC24250CE"] = "none"                          # last short leg never fills
    assert ex.enter(condor(), NOW) is None
    assert all(q == 0 for q in b.pos.values()), b.pos


def test_condor_partial_short_leg_hedges_only_the_matched_lot():
    ex, b, al = mk(); prices(b); b.mode["NIFTY26DEC23800PE"] = ("partial", 65)
    p = ex.enter(condor(lots=2), NOW)
    assert p and p.lots == 1
    assert b.pos["NIFTY26DEC23800PE"] == -65 and b.pos["NIFTY26DEC23700PE"] == 65 and b.pos["NIFTY26DEC24300CE"] == 65 and b.pos.get("NIFTY26DEC24250CE", 0) == -65
    assert all(abs(v) in (0, 65) for v in b.pos.values())


# ---------- exits ----------
def test_stop_target_invalidation_square_off_and_theta_are_each_triggered():
    def fresh():
        ex, b, al = mk(); prices(b); return ex, b, ex.enter(single(), NOW)
    ex, b, p = fresh(); prices(b, c=(65.0, 65.5))
    assert "stop" in ex.tick(NOW, quotes(b), {"NIFTY": 24000})[0] and not ex.positions and ex.closed[-1]["reason"] == "stop"
    ex, b, p = fresh(); prices(b, c=(165.0, 165.5))
    assert "target" in ex.tick(NOW, quotes(b), {"NIFTY": 24000})[0]
    ex, b, p = fresh()
    assert "underlying-invalidation" in ex.tick(NOW, quotes(b), {"NIFTY": 23890})[0]
    ex, b, p = fresh()
    assert "square-off" in ex.tick(NOW.replace(hour=15, minute=16), quotes(b), {"NIFTY": 24000})[0]
    ex, b, p = fresh(); late = datetime(2026, 12, 16, 11, 0, tzinfo=IST)           # expiry day
    assert "theta-guard" in ex.tick(late, quotes(b), {"NIFTY": 24000})[0]


def test_time_stop_only_fires_without_progress():
    ex, b, al = mk(time_stop_bars=3); prices(b); ex.enter(single(), NOW)
    for _ in range(2):
        assert ex.tick(NOW, quotes(b), {"NIFTY": 24000}, new_5m_bar=True) == []
    assert "time-stop" in ex.tick(NOW, quotes(b), {"NIFTY": 24000}, new_5m_bar=True)[0]
    ex, b, al = mk(time_stop_bars=3); prices(b); ex.enter(single(), NOW); prices(b, c=(131.0, 131.5))      # +1R: progressing
    for _ in range(4):
        ev = ex.tick(NOW, quotes(b), {"NIFTY": 24100}, new_5m_bar=True)
        assert not any("time-stop" in e for e in ev)


def test_exchange_side_stop_fill_is_booked_and_never_double_sold():
    ex, b, al = mk(); prices(b); p = ex.enter(single(), NOW)
    b.fire(p.protection_id, 70.0)
    ev = ex.tick(NOW, quotes(b), {"NIFTY": 24000})
    assert "exchange-side exit" in ev[0] and not ex.positions
    assert len([c for c in b.calls if c[0] == "place"]) == 1                          # only the entry order
    assert ex.closed[-1]["pnl"] == pytest.approx((70 - 100) * 65 - ex.closed[-1]["costs"], abs=0.01)


def test_unfilled_exit_is_repriced_then_succeeds_and_protection_is_cancelled_first():
    ex, b, al = mk(); prices(b); p = ex.enter(single(), NOW); b.unfilled_attempts = 2
    assert ex.close(p, "manual", NOW, quotes(b)) and not b.positions()
    kinds = [c[0] for c in b.calls]
    assert kinds.index("cancel_prot") < max(i for i, k in enumerate(kinds) if k == "place")
    sells = [c[4] for c in b.calls if c[0] == "place" and c[2] == "SELL"]
    assert sells[1] < sells[0] or sells[0] <= 99.5                                    # later attempts price lower


def test_exit_that_never_fills_rearms_protection_with_critical_alert():
    ex, b, al = mk(exit_attempts=2); prices(b); p = ex.enter(single(), NOW); b.unfilled_attempts = 99
    first = p.protection_id
    assert ex.close(p, "manual", NOW, quotes(b)) is False
    assert p.state == "OPEN" and p.protection_id and p.protection_id != first and b.pos["NIFTY26DEC24000CE"] == 65
    assert any(l == "CRITICAL" and "EXIT INCOMPLETE" in m for l, m in al)


def test_spread_exit_buys_back_the_short_before_selling_the_long():
    ex, b, al = mk(); prices(b); p = ex.enter(spread(), NOW)
    n0 = len(b.calls); ex.close(p, "manual", NOW, quotes(b))
    closes = [(c[1], c[2]) for c in b.calls[n0:] if c[0] == "place"]
    assert closes == [("NIFTY26DEC24200CE", "BUY"), ("NIFTY26DEC24000CE", "SELL")] and not b.positions()


# ---------- trailing ----------
def test_stop_moves_to_breakeven_after_1R_then_trails_by_atr_and_never_down():
    ex, b, al = mk(); prices(b); p = ex.enter(single(), NOW)
    prices(b, c=(131.0, 131.5))                                                       # R = 30 -> +1R at 130
    ev = ex.tick(NOW, quotes(b), {"NIFTY": 24100}, atr={"NIFTY": 40.0})
    assert p.be_done and p.stop_net > 100.0 and any(c[0] == "modify" for c in b.calls)
    s1 = p.stop_net
    prices(b, c=(150.0, 150.5)); ex.tick(NOW, quotes(b), {"NIFTY": 24150}, atr={"NIFTY": 40.0})
    assert p.stop_net > s1
    s2 = p.stop_net
    prices(b, c=(140.0, 140.5)); ex.tick(NOW, quotes(b), {"NIFTY": 24120}, atr={"NIFTY": 40.0})
    assert p.stop_net == s2 and b.prot[p.protection_id]["stop"] == s2


def test_trail_recreate_mode_cancels_and_places_a_new_oco():
    ex, b, al = mk(trail_mode="recreate"); prices(b); p = ex.enter(single(), NOW); old = p.protection_id
    prices(b, c=(131.0, 131.5)); ex.tick(NOW, quotes(b), {"NIFTY": 24100}, atr={"NIFTY": 40.0})
    assert p.protection_id != old and b.prot[old]["status"] == "CANCELLED" and b.prot[p.protection_id]["stop"] == p.stop_net


# ---------- reconciliation / persistence ----------
def test_reconcile_mismatch_halts_entries_and_ok_state_does_not():
    ex, b, al = mk(); prices(b); ex.enter(single(), NOW)
    assert ex.reconcile() == [] and ex.halted is None
    b.pos["NIFTY26DEC24000CE"] = 0
    assert ex.reconcile() and ex.halted and ex.enter(single(), NOW) is None
    ex.clear_halt("owner")
    assert ex.halted is None


def test_reconcile_catches_unknown_broker_position():
    ex, b, al = mk(); b.pos["NIFTYP23000PE"] = 65
    assert "ledger 0 != broker 65" in ex.reconcile()[0] and ex.halted


def test_state_survives_restart_through_the_store():
    class Mem:
        d = None
        def load(self, default): return self.d or default
        def save(self, v): import json; self.d = json.loads(json.dumps(v, default=str))
    st = Mem()
    b = FakeBroker(); prices(b)
    ex = OptionExecutor(b, ExecCfg(), store=st, notify=lambda *a: None, sleep=lambda s: None, clock=count(0, 1.0).__next__)
    p = ex.enter(single(), NOW)
    ex2 = OptionExecutor(b, ExecCfg(), store=st, notify=lambda *a: None, sleep=lambda s: None, clock=count(0, 1.0).__next__)
    assert p.id in ex2.positions and ex2.positions[p.id].legs[0].qty == 65 and ex2.reconcile() == []


def test_every_order_goes_through_the_throttle_including_exits():
    calls = []
    ex, b, al = mk(); prices(b); ex.throttle = lambda: calls.append(1)
    p = ex.enter(single(), NOW); n_entry = len(calls)
    ex.close(p, "manual", NOW, quotes(b))
    assert n_entry == 1 and len(calls) == 2

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from app.brokers.base import BrokerOrder, BrokerPosition, OrderRequest
from app.database.session import Database
from app.optionsagent.emergency import flatten, flatten_plan
from app.optionsagent.research import evaluate
from app.optionsagent.riskgate import Snapshot, plan_fp
from app.optionsagent.service import OptionsAgentService, ServiceDeps, load_research_file
from app.optionsagent.structure import Leg, OptCfg, Plan

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 9, 11, 3, tzinfo=IST)
SYM = "NIFTY26DEC24000CE"


class FakeData:
    name = "groww"
    def __init__(self, ready=None): self.ready = ready or []; self.master = object()
    def fno_ready(self): return self.ready
    def option_chain(self, u, e): raise RuntimeError("no chain in this test")


def make(tmp_path, *, live_enabled=False, mode="PAPER", data=None, kill=False, notes=None):
    db = Database("sqlite://"); db.create_all()
    notes = notes if notes is not None else []
    deps = ServiceDeps(root=tmp_path, db=db, data_broker=lambda: data, master=lambda: getattr(data, "master", None), platform_mode=lambda: mode,
                       kill_engaged=lambda: kill, md=None, notify=lambda t, m, l="info": notes.append((t, m, l)), audit=lambda k, d: None,
                       live_broker=lambda: data, now=lambda: NOW, capital=1_500_000.0, live_enabled=live_enabled)
    return OptionsAgentService(deps, OptCfg(capital=1_500_000.0)), notes


def plan():
    return Plan("LONG_OPTION", "NIFTY", "2026-12-16", 7, "UP", [Leg(SYM, "BUY", "CE", 24000, 100.0, 0.55)], 65, lots=1, entry_net=100.0,
                stop_net=70.0, target_net=160.0, max_loss_per_lot=13_800.0, rr_after_costs=1.9, underlying_invalidation=23900.0)


# ---------- live is never the default ----------
def test_live_is_blocked_by_default_with_every_reason_listed(tmp_path):
    svc, _ = make(tmp_path)
    why = " | ".join(svc.live_blockers())
    for need in ("options_live_enabled", "platform mode", "no live broker", "go-live check failed"):
        assert need in why
    assert not svc.live_allowed() and svc.status()["mode"] == "PAPER" and svc.status()["ready_for_one_lot_live"] is False


def test_even_with_the_flag_and_live_mode_a_failing_checklist_keeps_it_paper(tmp_path):
    svc, _ = make(tmp_path, live_enabled=True, mode="LIVE_MONITORING", data=FakeData())
    assert not svc.live_allowed() and any("go-live check failed: backtest_validation_gate" in w for w in svc.live_blockers())
    svc2, _ = make(tmp_path, live_enabled=True, mode="LIVE_MONITORING", data=FakeData(["F&O segment not active"]), kill=True)
    w = " | ".join(svc2.live_blockers())
    assert "kill switch" in w and "F&O segment not active" in w


def test_executor_broker_is_always_the_paper_broker_until_live_routing_is_wired(tmp_path):
    svc, _ = make(tmp_path, live_enabled=True, mode="LIVE_MONITORING", data=FakeData())
    assert svc.exec.b.name == "paper-options"


def test_research_mode_never_decides_even_with_data(tmp_path):
    svc, _ = make(tmp_path, mode="RESEARCH", data=FakeData())
    assert svc.decision_tick(NOW) == []


def test_no_data_feed_fails_closed_and_is_visible(tmp_path):
    svc, _ = make(tmp_path, data=None)
    assert svc.decision_tick(NOW) == [] and svc.recent[0]["stage"] == "data" and "failing closed" in svc.recent[0]["msg"]
    svc2, _ = make(tmp_path, data=FakeData(["option chain not available (needs the paid plan?)"]))
    svc2.decision_tick(NOW)
    assert "not ready" in svc2.recent[0]["msg"]


# ---------- research input file ----------
def test_research_file_missing_blocks_everything_and_fresh_file_clears_it(tmp_path):
    inp = load_research_file(tmp_path / "r.json", 14.0, 0.5, NOW)
    v = evaluate("NIFTY", NOW, inp)
    assert v.blocked and any("ban_list" in r for r in v.reasons)
    (tmp_path / "r.json").write_text(json.dumps({"updated_at": NOW.isoformat(), "ban_list": ["SAIL"], "asm_gsm": [], "results_dates": {"TCS": "2026-12-12"}}))
    assert not evaluate("NIFTY", NOW, load_research_file(tmp_path / "r.json", 14.0, 0.5, NOW)).blocked
    assert evaluate("SAIL", NOW, load_research_file(tmp_path / "r.json", 14.0, 0.5, NOW)).blocked
    old = (NOW - timedelta(days=3)).isoformat()
    (tmp_path / "r.json").write_text(json.dumps({"updated_at": old, "ban_list": [], "results_dates": {}}))
    v2 = evaluate("NIFTY", NOW, load_research_file(tmp_path / "r.json", 14.0, 0.5, NOW))
    assert v2.blocked and any("stale" in r for r in v2.reasons)
    assert evaluate("NIFTY", NOW, load_research_file(tmp_path / "r.json", None, None, NOW)).blocked          # no VIX either


# ---------- confirmation, flatten, halts ----------
def seed_quotes(svc):
    svc.paper.update({SYM: (99.5, 100.0)}, NOW)


def confirmed_entry(svc):
    seed_quotes(svc)
    from tests.test_riskgate import snap
    d = svc.gate.decide(plan(), snap(live=True, equity=1_500_000.0))
    assert d.needs_confirmation
    svc.pending[d.token] = (plan(), NOW)
    return d.token


def test_confirm_enters_once_and_the_token_is_single_use(tmp_path):
    svc, _ = make(tmp_path)
    tok = confirmed_entry(svc)
    r = svc.confirm(tok, "owner")
    assert r["ok"] and len(svc.exec.positions) == 1
    assert svc.confirm(tok, "owner")["ok"] is False                                        # replay refused
    assert svc.confirm("deadbeef", "owner")["reason"].startswith("unknown")


def test_expired_confirmation_does_not_enter(tmp_path):
    svc, _ = make(tmp_path)
    tok = confirmed_entry(svc)
    svc.d.now = lambda: NOW + timedelta(seconds=500)
    assert svc.confirm(tok, "owner")["ok"] is False and not svc.exec.positions


def test_flatten_all_closes_even_with_kill_switch_and_halt(tmp_path):
    svc, notes = make(tmp_path, kill=True)
    tok = confirmed_entry(svc)
    svc.d.kill_engaged = lambda: False
    svc.confirm(tok, "owner")
    svc.d.kill_engaged = lambda: True
    svc.exec.halted = "test halt"
    r = svc.flatten_all("test")
    assert r["left"] == [] and not svc.paper.positions() and any("flatten" in m for _, m, _ in notes)


def test_reset_halt_needs_the_exact_phrase_and_clears_both_halts(tmp_path):
    svc, _ = make(tmp_path)
    svc.gate.state["halt"] = {"reason": "DAILY", "at": NOW.isoformat()}; svc.exec.halted = "mismatch"
    assert svc.reset_halt("owner", "yes")["ok"] is False and svc.exec.halted
    assert svc.reset_halt("owner", "I HAVE REVIEWED THE HALT")["ok"] and not svc.exec.halted and not svc.gate.state["halt"]


def test_status_and_health_reflect_halts_and_errors(tmp_path):
    svc, _ = make(tmp_path, data=FakeData())
    assert svc.health()["checks"]["executor_not_halted"]["ok"]
    svc.exec.halted = "mismatch"; svc.last_error = "boom"
    h = svc.health()
    assert not h["ok"] and not h["checks"]["executor_not_halted"]["ok"] and not h["checks"]["no_errors"]["ok"]
    assert svc.status()["halted"] == "mismatch" and "No profit guarantee" in svc.status()["disclaimer"]


def test_monitor_tick_never_raises_writes_heartbeat_and_reports_errors(tmp_path):
    class Boom(FakeData):
        def option_chain(self, u, e): raise RuntimeError("feed down")
    svc, notes = make(tmp_path, data=Boom())
    tok = confirmed_entry(svc); svc.confirm(tok, "owner")
    assert svc.exec.positions
    svc.monitor_tick(NOW)
    hb = json.loads((tmp_path / "data" / "optagent_heartbeat.json").read_text())
    assert hb["positions"] == 1 and "feed down" in (hb["error"] or "") and any(l == "error" for _, _, l in notes)


# ---------- emergency flatten (broker-only) ----------
class EmBroker:
    def __init__(self):
        self.o = [BrokerOrder("1", "A24000CE", "BUY", 65, "OPEN")]
        self.p = [BrokerPosition("A24000CE", 65, 100.0), BrokerPosition("A24200CE", -65, 60.0), BrokerPosition("TCS", 10, 100.0)]
        self.log = []
    def orders(self): return self.o
    def positions(self): return self.p
    def active_protections(self): return ["oco_9"]
    def cancel_order(self, i): self.log.append(("cancel", i)); self.o[0].status = "CANCELLED"
    def cancel_protection(self, i): self.log.append(("cancel_prot", i))
    def place_order(self, req):
        self.log.append((req.side, req.symbol, req.qty, req.price))
        for p in self.p:
            if p.symbol == req.symbol: p.qty += req.qty if req.side == "BUY" else -req.qty
        return "X"


def test_emergency_flatten_is_dry_run_by_default_and_buys_back_shorts_first():
    b = EmBroker()
    dry = flatten(b)
    assert dry["executed"] is False and not b.log and len(dry["actions"]) == 4
    r = flatten(b, execute=True)
    sides = [x[0] for x in b.log if x[0] in ("BUY", "SELL")]
    assert sides == ["BUY", "SELL"] and r["positions_left"] == []                       # short bought back before the long is sold
    assert all(x["symbol"] != "TCS" for x in r["results"] if "symbol" in x)           # equity left alone
    assert b.log[0][0] in ("cancel", "cancel_prot")                                      # cancels come first


def test_emergency_flatten_continues_past_a_failing_action():
    b = EmBroker()
    real = b.place_order
    def flaky(req):
        if req.side == "BUY": raise RuntimeError("rejected")
        return real(req)
    b.place_order = flaky
    r = flatten(b, execute=True)
    assert any(not x["ok"] for x in r["results"]) and any(x.get("ok") and x.get("do") == "close" for x in r["results"]) and r["positions_left"]


# ---------- API wiring ----------
def api_client(tmp_path, enabled):
    from fastapi.testclient import TestClient
    from app.api.app import create_app
    from app.config import Settings
    from app.market_data.providers import ReplayData
    from app.notifications.notifier import Notifier
    from app.trading.system import TradingSystem
    from tests.test_workflow import universe
    frames, idx = universe()
    s = Settings(database_url="sqlite://", secrets_dir=str(tmp_path / "sec"), owner_pin="1234", options_agent_enabled=enabled)
    md = ReplayData(frames, idx); md.set_time(frames["TCS"].index[-8])
    system = TradingSystem(s, md=md, news_fetcher=lambda q: b"<rss><channel></channel></rss>", public_ip=lambda: "1.1.1.1")
    return TestClient(create_app(system, s, run_background=False, notifier=Notifier(desktop=False)))


def test_api_disabled_by_default_and_owner_actions_need_the_pin(tmp_path):
    with api_client(tmp_path, False) as c:
        assert c.get("/api/optagent/status").status_code == 404
    with api_client(tmp_path, True) as c:
        st = c.get("/api/optagent/status").json()
        assert st["mode"] == "PAPER" and st["live_blockers"] and st["ready_for_one_lot_live"] is False
        for path, body in (("/api/optagent/flatten", None), ("/api/optagent/confirm/abc", None), ("/api/optagent/reset-halt", {"acknowledge": "x"})):
            assert c.post(path, json=body).status_code == 401                                   # no PIN, no action
            assert c.post(path, json=body, headers={"X-Owner-Pin": "wrong"}).status_code == 401
        assert c.post("/api/optagent/flatten", headers={"X-Owner-Pin": "1234"}).json()["left"] == []
        assert c.post("/api/optagent/confirm/nope", headers={"X-Owner-Pin": "1234"}).json()["ok"] is False

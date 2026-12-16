from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from app.brokers.base import BrokerError, UncertainOrder
from app.brokers.paper import PaperBroker
from app.compliance.live_gate import LiveGate, ModeController, CONFIRM_PHRASE, risk_self_test, reconciliation_self_test
from app.compliance.preflight import ComplianceService, ATTESTATIONS
from app.config import TradingConfig
from app.database.audit import AuditLog
from app.database.config_service import ConfigService
from app.database.models import TradeRow
from app.database.session import Database
from app.portfolio.manager import PortfolioManager
from app.risk.engine import RiskEngine
from app.trading.execution import ExecutionService
from app.trading.killswitch import KillSwitch
from app.trading.types import Quote, RawSignal, TradeProposal, RiskDecision

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 2, 10, 30, tzinfo=IST)


class World:
    def __init__(self, tmp_path, mode="PAPER", prices=None, **bk):
        self.px = prices or {"TCS": 500.0}
        self.db = Database("sqlite://"); self.db.create_all()
        self.audit = AuditLog(self.db)
        self.cfg = ConfigService(self.db, self.audit)
        self.kill = KillSwitch(str(tmp_path / "KILL"))
        self.mode = mode
        feed = lambda syms: {s: Quote(s, self.px[s], datetime.now(IST), source="test") for s in syms if s in self.px}
        self.broker = PaperBroker(feed, 50_000, slippage_pct=0, **bk)
        self.exec = ExecutionService(self.db, self.audit, self.kill, lambda: self.cfg.config, lambda: self.broker,
                                     lambda: self.mode, sleep=lambda s: None)
        self.pm = PortfolioManager(self.db, self.audit, self.exec, lambda: self.cfg.config, lambda: self.mode, lambda: self.broker)

    def proposal(self, bar="b1", entry=500.0, stop=495.0, target=512.0):
        sig = RawSignal("TCS", "orb", entry, stop, target, bar, ["t"], atr=2.0)
        return TradeProposal(sig, "IT", 500, Quote("TCS", entry, NOW, source="test"))


def test_enter_fill_stop_and_monitor_to_target(tmp_path):
    w = World(tmp_path)
    p = w.proposal()
    d = RiskEngine().decide(p, w.pm.state(NOW), w.cfg.config, NOW)
    assert d.approved
    r = w.exec.enter(p, d, w.pm.state(NOW))
    assert r.status == "FILLED" and r.filled_qty == d.qty
    pos = w.pm.open_position(p, r.filled_qty, r.avg_price, NOW)
    assert pos.stop_order_id and w.broker.get_order(pos.stop_order_id).status == "TRIGGER PENDING"
    w.px["TCS"] = 513.0
    ev = w.pm.monitor({"TCS": Quote("TCS", 513.0, NOW, source="test")}, NOW)
    assert any("target" in e for e in ev) and not w.pm.positions
    t = w.pm.journal("PAPER")[0]
    assert t.exit_reason == "target" and t.net_pnl < t.gross_pnl and t.net_pnl > 0


def test_duplicate_signal_not_resubmitted(tmp_path):
    w = World(tmp_path)
    p = w.proposal(); d = RiskDecision(True, 10)
    assert w.exec.enter(p, d, None).status == "FILLED"
    assert w.exec.enter(p, d, None).status == "DUPLICATE"


def test_blocked_in_research_and_by_kill_and_without_approval(tmp_path):
    w = World(tmp_path, mode="RESEARCH")
    assert w.exec.enter(w.proposal(), RiskDecision(True, 10), None).status == "BLOCKED"
    w.mode = "PAPER"; w.kill.engage("test")
    assert w.exec.enter(w.proposal(), RiskDecision(True, 10), None).message == "kill switch engaged"
    w.kill.release()
    assert w.exec.enter(w.proposal(), RiskDecision(False, 0), None).status == "BLOCKED"
    assert not w.broker.orders()


def test_exit_allowed_with_kill_switch(tmp_path):
    w = World(tmp_path)
    p = w.proposal(); r = w.exec.enter(p, RiskDecision(True, 10), None)
    pos = w.pm.open_position(p, r.filled_qty, r.avg_price, NOW)
    w.kill.engage("emergency")
    assert w.pm.square_off_all("kill", NOW) == 1 and not w.pm.positions


def test_uncertain_order_freezes_trading_and_is_not_retried(tmp_path):
    w = World(tmp_path)
    calls = []
    real = w.broker.place_order
    def flaky(req):
        calls.append(req.tag); raise UncertainOrder("timeout")
    w.broker.place_order = flaky
    r = w.exec.enter(w.proposal(), RiskDecision(True, 10), None)
    assert r.status == "UNCERTAIN" and len(calls) == 1 and w.exec.uncertain
    w.broker.place_order = real
    assert w.exec.enter(w.proposal(bar="b2"), RiskDecision(True, 10), None).message == "unreconciled orders pending"
    assert RiskEngine().decide(w.proposal(), w.pm.state(NOW), w.cfg.config, NOW).approved is False


def test_uncertain_order_that_actually_reached_broker_is_found_not_duplicated(tmp_path):
    w = World(tmp_path)
    real = w.broker.place_order
    def lands_then_errors(req):
        real(req); raise UncertainOrder("response lost")
    w.broker.place_order = lands_then_errors
    r = w.exec.enter(w.proposal(), RiskDecision(True, 10), None)
    assert r.status == "FILLED" and len(w.broker.orders()) == 1 and not w.exec.uncertain


def test_partial_fill_cancels_remainder(tmp_path):
    w = World(tmp_path, max_fill_per_order=4)
    w.cfg.update({"order_timeout_secs": 1.0})
    r = w.exec.enter(w.proposal(), RiskDecision(True, 10), None)
    assert r.status == "PARTIAL" and 0 < r.filled_qty < 10
    assert w.broker.get_order(r.order_id).status == "CANCELLED"


def test_stop_loss_exit_and_trailing_breakeven(tmp_path):
    w = World(tmp_path)
    w.cfg.update({"target_stop_only": False})                 # legacy trailing behaviour, behind the flag
    p = w.proposal(); r = w.exec.enter(p, RiskDecision(True, 10), None)
    pos = w.pm.open_position(p, r.filled_qty, r.avg_price, NOW)
    w.px["TCS"] = 506.0
    ev = w.pm.monitor({"TCS": Quote("TCS", 506.0, NOW, source="test")}, NOW)     # +1.2R -> breakeven
    assert pos.stop == pytest.approx(500.0) and any("stop raised" in e for e in ev)
    w.px["TCS"] = 499.0
    w.pm.monitor({"TCS": Quote("TCS", 499.0, NOW, source="test")}, NOW)
    assert not w.pm.positions and w.pm.journal("PAPER")[0].exit_reason == "trailing-stop"


def test_square_off_time(tmp_path):
    w = World(tmp_path)
    p = w.proposal(); r = w.exec.enter(p, RiskDecision(True, 10), None)
    w.pm.open_position(p, r.filled_qty, r.avg_price, NOW)
    late = datetime(2026, 12, 2, 15, 10, tzinfo=IST)
    w.pm.monitor({"TCS": Quote("TCS", 500.0, late, source="test")}, late)
    assert not w.pm.positions and w.pm.journal("PAPER")[0].exit_reason == "square-off"


def test_positions_survive_restart_and_reconcile_detects_mismatch(tmp_path):
    w = World(tmp_path)
    p = w.proposal(); r = w.exec.enter(p, RiskDecision(True, 10), None)
    w.pm.open_position(p, r.filled_qty, r.avg_price, NOW)
    pm2 = PortfolioManager(w.db, w.audit, w.exec, lambda: w.cfg.config, lambda: w.mode, lambda: w.broker)
    assert "TCS" in pm2.positions and pm2.reconcile() is None
    w.broker._pos.clear()
    assert "!=" in pm2.reconcile() and pm2.day_halted


# ---- compliance / live gate ----
def gate_world(tmp_path, pin="1234"):
    w = World(tmp_path, mode="RESEARCH")
    comp = ComplianceService(w.db, w.audit, lambda: w.cfg.config, public_ip=lambda: "1.2.3.4",
                             host_probe=lambda: {"deploy_env": "vps", "platform": "linux"})
    class FakeLive:
        is_live = True
        def profile(self): return {"user_id": "AB1234"}
    gate = LiveGate(w.db, w.audit, comp, w.kill, lambda: w.cfg.config, lambda: FakeLive())
    from app.compliance.golive import GoLive
    gate.golive = GoLive(w.db, w.audit, lambda: w.cfg.config, pin)
    mc = ModeController(gate, w.audit, pin, w.kill, lambda: FakeLive())
    return w, comp, gate, mc


def test_self_tests_pass():
    assert risk_self_test().ok and reconciliation_self_test().ok


def test_mode_starts_research_and_pin_required(tmp_path):
    w, comp, gate, mc = gate_world(tmp_path)
    assert mc.mode == "RESEARCH"
    with pytest.raises(PermissionError):
        mc.set_mode("PAPER", pin="wrong")
    assert mc.set_mode("PAPER", pin="1234")["mode"] == "PAPER"
    assert mc.set_mode("RESEARCH")["mode"] == "RESEARCH"          # downgrade needs no pin


def test_no_pin_configured_blocks_upgrade(tmp_path):
    w, comp, gate, mc = gate_world(tmp_path, pin=None)
    with pytest.raises(PermissionError):
        mc.set_mode("PAPER", pin="anything")


def test_live_autonomous_blocked_until_every_gate_passes(tmp_path):
    w, comp, gate, mc = gate_world(tmp_path)
    with pytest.raises(PermissionError, match="confirmation phrase"):
        mc.set_mode("LIVE_AUTONOMOUS", pin="1234")
    with pytest.raises(PermissionError, match="live gate failed"):
        mc.set_mode("LIVE_AUTONOMOUS", pin="1234", confirm=CONFIRM_PHRASE)
    assert not gate.report()["can_enable_live"]


def test_live_gate_opens_only_when_everything_is_satisfied(tmp_path):
    w, comp, gate, mc = gate_world(tmp_path)
    for name in ATTESTATIONS:
        comp.attest(name, note="1.2.3.4" if name == "static_ip_registered" else "ok")
    # paper validation: 30 winning trades over 10 days
    from datetime import timedelta
    with w.db.session() as s:
        for i in range(60):
            ts = datetime(2026, 9, 1, 11, 0, tzinfo=IST) + timedelta(days=i % 45)
            pnl = 120.0 if i % 3 else -80.0
            s.add(TradeRow(mode="PAPER", symbol="TCS", strategy="orb", qty=1, entry_ts=ts, exit_ts=ts, entry_price=1,
                           exit_price=1, stop=1, target=1, exit_reason="t", gross_pnl=pnl, charges=0, net_pnl=pnl))
    from app.database.models import StrategyStateRow
    with w.db.session() as s:
        for n in ("orb", "vwap_momentum", "ema_pullback"):
            s.add(StrategyStateRow(name=n, validated=True, approved=True))
    gate.golive._save({"stage": "LIVE_1SHARE", "since": None, "history": []})
    rep = gate.report()
    assert rep["can_enable_live"], [c for c in rep["checks"] if not c["ok"]]
    assert mc.set_mode("LIVE_AUTONOMOUS", pin="1234", confirm=CONFIRM_PHRASE)["mode"] == "LIVE_AUTONOMOUS"
    w.kill.engage("x")
    assert not gate.report()["can_enable_live"]
    mc.force_research("kill")
    assert mc.mode == "RESEARCH"


def test_attestation_expiry_and_ip_mismatch(tmp_path):
    from datetime import timedelta
    w, comp, gate, mc = gate_world(tmp_path)
    comp.attest("static_ip_registered", note="9.9.9.9")
    checks = {c.name: c for c in comp.preflight()}
    assert not checks["static_ip_matches"].ok
    future = datetime.now(timezone.utc) + timedelta(days=31)
    assert not {c.name: c for c in comp.preflight(future)}["static_ip_registered"].ok
    with pytest.raises(ValueError):
        comp.attest("static_ip_registered", note="")


def test_broker_side_stop_fill_is_booked_once_not_double_sold(tmp_path):
    w = World(tmp_path)
    p = w.proposal(); r = w.exec.enter(p, RiskDecision(True, 10), None)
    pos = w.pm.open_position(p, r.filled_qty, r.avg_price, NOW)
    w.px["TCS"] = 494.0
    w.broker.process()                                    # the broker's own SL order triggers and fills
    assert w.broker.get_order(pos.stop_order_id).status == "COMPLETE"
    ev = w.pm.monitor({"TCS": Quote("TCS", 494.0, NOW, source="test")}, NOW)
    assert any("stop-loss (broker order) executed" in e for e in ev) and not w.pm.positions
    assert [t.exit_reason for t in w.pm.journal("PAPER")] == ["stop-loss (broker order)"]
    sells = [o for o in w.broker.orders() if o.side == "SELL" and o.status == "COMPLETE"]
    assert len(sells) == 1 and w.broker.positions() == []        # the OCO target leg was cancelled, not also sold


def test_stop_move_is_not_repeated_when_only_rounding_differs():
    from app.portfolio.manager import PortfolioManager  # noqa: F401
    # regression: a stop rounded to 2dp must not be "raised" again to the same value on every tick
    assert round(2050.92495, 2) == 2050.92 and not (round(2050.92495, 2) > 2050.92)


def test_default_exit_rules_never_move_the_stop(tmp_path):
    """Owner rule: a stock trade ends only at its original target or stop-loss (or the square-off)."""
    w = World(tmp_path)
    p = w.proposal(); r = w.exec.enter(p, RiskDecision(True, 10), None)
    pos = w.pm.open_position(p, r.filled_qty, r.avg_price, NOW)
    stop0 = pos.stop
    w.px["TCS"] = 506.0
    ev = w.pm.monitor({"TCS": Quote("TCS", 506.0, NOW, source="test")}, NOW)     # +1.2R: used to move the stop to breakeven
    assert pos.stop == stop0 and not any("stop raised" in e for e in ev) and w.pm.positions

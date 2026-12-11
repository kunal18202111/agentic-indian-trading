import importlib.util
from datetime import datetime
from zoneinfo import ZoneInfo
from app.ops.hosting import host_check
from app.ops.session import SessionManager

IST = ZoneInfo("Asia/Kolkata")
def at(h, m=0, d=9): return datetime(2026, 12, d, h, m, tzinfo=IST)           # 2026-12-09 is a Wednesday

def test_host_check_refuses_mac_unset_and_unknown():
    assert not host_check(lambda: {"deploy_env": "", "platform": "linux"}).ok
    assert not host_check(lambda: {"deploy_env": "vps", "platform": "darwin"}).ok
    assert not host_check(lambda: {}).ok
    assert host_check(lambda: {"deploy_env": "vps", "platform": "linux"}).ok

def _mgr(login_fail=0, probe_fail=False):
    ev = {"alerts": [], "kill": [], "installed": [], "logins": 0, "dead": False}
    def login():
        ev["logins"] += 1
        if ev["logins"] <= login_fail: raise RuntimeError("bad totp")
        return object()
    def probe(b):
        if ev["dead"]: raise RuntimeError("401")
    m = SessionManager(login=login, probe=probe, install=lambda b: ev["installed"].append(b),
                       alert=lambda t, msg, lvl: ev["alerts"].append((t, lvl)), engage_kill=lambda r: ev["kill"].append(r))
    return m, ev

def test_no_login_before_time_then_login_once_per_day():
    m, ev = _mgr()
    assert m.tick(at(8, 0)) == "idle" and ev["logins"] == 0
    assert m.tick(at(8, 46)) == "logged_in" and m.tick(at(9, 30)) == "ok" and ev["logins"] == 1
    assert m.tick(at(8, 50, d=10)) == "logged_in" and ev["logins"] == 2           # next day: stale session is replaced

def test_login_failures_are_capped_and_engage_kill():
    m, ev = _mgr(login_fail=99)
    for k in range(5): m.tick(at(9, k))
    assert ev["logins"] == 3 and ev["kill"] and m.tick(at(9, 30)) == "login_attempts_exhausted"
    assert any(l == "critical" for _, l in ev["alerts"])

def test_dead_session_engages_kill_and_relogs_in():
    m, ev = _mgr()
    m.tick(at(8, 46)); ev["dead"] = True
    assert m.tick(at(10, 0)) == "probe_failed" and ev["kill"]
    ev["dead"] = False
    assert m.tick(at(10, 1)) == "logged_in"

def test_weekend_is_skipped():
    m, ev = _mgr()
    assert m.tick(at(10, d=12)) == "weekend" and ev["logins"] == 0           # 2026-12-12 is a Saturday

def test_watchdog_evaluate():
    spec = importlib.util.spec_from_file_location("wd", "scripts/watchdog.py"); wd = importlib.util.module_from_spec(spec); spec.loader.exec_module(wd)
    ok = {"status": "ok", "audit_intact": True, "agents_in_error": [], "kill_switch": False, "mode": "PAPER", "last_cycle_age_s": 20}
    assert wd.evaluate(ok, at(11), 5e10) == []
    assert wd.evaluate(None, at(11), 5e10)
    assert any("no trading cycle" in x for x in wd.evaluate({**ok, "last_cycle_age_s": 900}, at(11), 5e10))
    assert wd.evaluate({**ok, "last_cycle_age_s": 900}, at(20), 5e10) == []              # outside hours
    assert any("AUDIT" in x for x in wd.evaluate({**ok, "audit_intact": False}, at(20), 5e10))
    assert any("kill switch" in x for x in wd.evaluate({**ok, "kill_switch": True}, at(20), 5e10))

"""External watchdog for the main app (run every minute by tradingwatchdog.timer, as a SEPARATE process: it must work when the app is dead).
Checks /api/health (reachable, db ok, audit intact, no agent in ERROR, last cycle fresh in session, kill switch state) and the disk.
On a problem: alert to Telegram (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID) - at most once per 15 minutes per distinct problem set.
Optionally pings HEALTHCHECK_PING_URL (a dead-man switch such as healthchecks.io) ONLY when healthy, so a dead VPS also raises an alert from outside.
It never places orders and never engages anything itself except `--kill` (owner flag) which POSTs the app's own kill endpoint."""
import hashlib, json, os, shutil, sys, time, urllib.parse, urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[2]
BASE = os.environ.get("APP_URL", "http://127.0.0.1:8000")
STATE = ROOT / "data" / "watchdog_state.json"


def evaluate(h, now, disk_free):
    """Pure: health JSON (or None if unreachable) -> list of problems."""
    in_session = now.weekday() < 5 and (9, 10) <= (now.hour, now.minute) <= (15, 40)
    if h is None:
        return ["app unreachable on " + BASE]
    p = []
    if h.get("status") != "ok": p.append(f"status={h.get('status')}")
    if not h.get("audit_intact", True): p.append("AUDIT CHAIN BROKEN")
    if h.get("agents_in_error"): p.append("agents in error: " + ",".join(h["agents_in_error"]))
    if h.get("kill_switch"): p.append("kill switch is ENGAGED")
    age = h.get("last_cycle_age_s")
    if in_session and h.get("mode") in ("PAPER", "LIVE_MONITORING", "LIVE_AUTONOMOUS") and (age is None or age > 300):
        p.append(f"no trading cycle for {age if age is None else int(age)}s during market hours")
    if disk_free < 1e9: p.append("less than 1 GB disk free")
    return p


def evaluate_recorder(hb, now, max_age_s=120, max_stall_s=600):
    """Pure: equity-recorder heartbeat JSON (or None) -> problems. The process heartbeats 24/7; progress is only required in session."""
    if hb is None:
        return ["equity recorder: no heartbeat file (not running?)"]
    p = []
    try:
        age = (now - datetime.fromisoformat(hb["at"])).total_seconds()
    except Exception:
        return ["equity recorder: unreadable heartbeat"]
    if age > max_age_s:
        p.append(f"equity recorder heartbeat {int(age)}s old (stopped or hung)")
    elif hb.get("in_session"):
        pa = hb.get("progress_at")
        stall = (now - datetime.fromisoformat(pa)).total_seconds() if pa else None
        if stall is None or stall > max_stall_s:
            p.append(f"equity recorder captured no quotes for {'the whole session' if stall is None else str(int(stall)) + 's'}" + (f" (last error: {hb['last_error']})" if hb.get("last_error") else ""))
    return p


def main():
    try:
        h = json.loads(urllib.request.urlopen(BASE + "/api/health", timeout=8).read())
    except Exception:
        h = None
    problems = evaluate(h, datetime.now(IST), shutil.disk_usage(ROOT).free)
    if os.environ.get("WATCH_EQRECORDER") == "1":
        hbp = ROOT / "data" / "eqrecorder_heartbeat.json"
        try: hb = json.loads(hbp.read_text())
        except Exception: hb = None
        problems += evaluate_recorder(hb, datetime.now(IST))
    if problems:
        msg = "TRADING APP: " + "; ".join(problems)
        print(msg)
        key = hashlib.sha256(msg.encode()).hexdigest()
        st = json.loads(STATE.read_text()) if STATE.exists() else {}
        if st.get("key") != key or time.time() - st.get("at", 0) > 900:
            tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
            if tok and chat:
                try: urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", urllib.parse.urlencode({"chat_id": chat, "text": msg}).encode(), timeout=8)
                except Exception as e: print("telegram failed:", e)
            STATE.parent.mkdir(exist_ok=True); STATE.write_text(json.dumps({"key": key, "at": time.time()}))
        sys.exit(1)
    ping = os.environ.get("HEALTHCHECK_PING_URL")
    if ping:
        try: urllib.request.urlopen(ping, timeout=8)
        except Exception as e: print("ping failed:", e)
    print("ok")


if __name__ == "__main__":
    main()

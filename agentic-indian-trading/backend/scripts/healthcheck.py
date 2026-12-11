"""Dead-man check for the options agent. Run every minute from a systemd timer / cron. Exit 0 = healthy, 1 = unhealthy (and an alert is sent).
Outside market hours only the heartbeat's existence is checked. Alerts go to Telegram if TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID are set."""
import json, os, sys, time, urllib.parse, urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
ROOT = Path(__file__).resolve().parents[2]
IST = ZoneInfo("Asia/Kolkata")
now = datetime.now(IST)
in_session = now.weekday() < 5 and (9, 10) <= (now.hour, now.minute) <= (15, 40)
problems = []
hb = ROOT / "data" / "optagent_heartbeat.json"
if not hb.exists():
    problems.append("no heartbeat file: the agent has never run here")
else:
    age = time.time() - hb.stat().st_mtime
    d = json.loads(hb.read_text())
    if in_session and age > 90:
        problems.append(f"heartbeat is {age:.0f}s old during market hours (agent stopped or hung)")
    if d.get("halted"):
        problems.append(f"agent is HALTED: {d['halted']}")
    if d.get("error"):
        problems.append(f"agent error: {d['error']}")
try:
    import shutil
    if shutil.disk_usage(ROOT).free < 1e9:
        problems.append("less than 1 GB disk free")
except Exception:
    pass
if problems:
    msg = "OPTIONS AGENT UNHEALTHY: " + "; ".join(problems)
    print(msg)
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if tok and chat:
        try:
            urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", urllib.parse.urlencode({"chat_id": chat, "text": msg}).encode(), timeout=8)
        except Exception as e:
            print("telegram failed:", e)
    sys.exit(1)
print("ok")

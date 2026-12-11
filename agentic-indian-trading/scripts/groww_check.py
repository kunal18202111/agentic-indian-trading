"""READ-ONLY Groww connection check. Places no orders. Credentials are read from .env, never printed."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from dotenv import dotenv_values

from app.brokers.groww.broker import GrowwBroker, GrowwClient, login

v = dotenv_values(ROOT / ".env")
try:
    b = GrowwBroker(GrowwClient(login(v.get("GROWW_API_KEY", ""), v.get("GROWW_TOTP_SECRET", ""), v.get("GROWW_API_SECRET", ""))))
except Exception as e:
    sys.exit(f"LOGIN FAILED: {type(e).__name__}: {str(e)[:200]}")
print("login: OK")
print("profile:", b.profile())
print("funds (clear cash):", b.funds())
why = b.equity_ready()
print("equity trading ready:", "YES" if not why else "NO - " + "; ".join(why))
if not why:
    q = b.quote(["INFY", "TCS"])
    print("quotes:", {k: (x.ltp, x.source) for k, x in q.items()})
    print("open orders:", len(b.orders()), "| positions:", len(b.positions()))

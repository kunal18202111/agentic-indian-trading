"""Run on YOUR machine once: shows whether Groww live data works on your plan and which index symbols resolved.
Usage (from backend/):  python scripts/groww_data_check.py     Reads GROWW_* from .env; prints no secrets."""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from app.config import Settings
from app.brokers.groww.broker import login
from app.market_data.groww_live import GrowwLive, INDEX_CANDIDATES

s = Settings()
g = GrowwLive(lambda: login(s.groww_api_key, s.groww_totp_secret or "", s.groww_api_secret or ""))
snaps = g.index_snaps(list(INDEX_CANDIDATES))
for n in INDEX_CANDIDATES:
    sn = snaps.get(n)
    print(f"{n:14s}", f"{sn.last:>10.2f} {sn.change_pct:+.2f}% prev {sn.prev_close} @ {sn.ts:%H:%M:%S}  via {g._resolved.get(n)}" if sn else "NOT RESOLVED (symbol unknown or plan lacks live data)")
print("RELIANCE:", g.stock_snaps(["RELIANCE"]).get("RELIANCE"))
print("last_error:", g.last_error)
snaps2 = g.index_snaps(list(INDEX_CANDIDATES))
print("second poll (fast get_ltp path) resolved:", len(snaps2), "of", len(INDEX_CANDIDATES))
try:
    df = g.candles("NSE", "NIFTY", "5m", 2)
    print("NIFTY 5m candles:", len(df), "last", df.index[-1], float(df["close"].iloc[-1]))
except Exception as e:
    print("candles failed:", e)

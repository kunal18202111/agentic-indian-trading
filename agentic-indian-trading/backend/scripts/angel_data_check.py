"""Run once on YOUR machine after adding ANGEL_* to .env. Prints whether the free Angel One feed works and which index
tokens resolved. Prints no secrets.   Usage (from backend/):  python scripts/angel_data_check.py"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from app.config import Settings
from app.market_data.angel_live import AngelLive, ScripMaster, INDEX_SYMBOLS, login

s = Settings()
a = AngelLive(lambda: login(s), ScripMaster(s.secrets_dir))
snaps = a.index_snaps(list(INDEX_SYMBOLS))
for n in INDEX_SYMBOLS:
    sn, p = snaps.get(n), a.scrips.index(n)
    print(f"{n:13s}", f"{sn.last:>10.2f} {sn.change_pct:+.2f}% prev {sn.prev_close} @ {sn.ts:%H:%M:%S}  token {p}" if sn else f"NOT RESOLVED token {p}")
print("RELIANCE:", a.stock_snaps(["RELIANCE"]).get("RELIANCE"))
try:
    df = a.candles(*a.scrips.index("NIFTY 50"), "5m", 2)
    print("NIFTY 5m candles:", len(df), "last", df.index[-1], float(df["close"].iloc[-1]))
except Exception as e:
    print("candles failed:", e)
print("last_error:", a.last_error)

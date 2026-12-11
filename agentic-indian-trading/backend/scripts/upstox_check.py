"""One-off check of the Upstox read-only data feed with YOUR token (read-only calls only; no orders possible with an Analytics token).
   UPSTOX_ACCESS_TOKEN=... python scripts/upstox_check.py        (or set it in .env)
Prints: instrument master size, quotes for a few symbols and indices, a daily-candle sample, and the last error. Paste the output if something
looks wrong - response shapes in upstox_live.py are unverified until this runs once."""
import sys, os
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import Settings
from app.market_data.upstox_live import UpstoxLive

s = Settings(); tok = s.upstox_access_token or os.environ.get("UPSTOX_ACCESS_TOKEN")
if not tok:
    sys.exit("set UPSTOX_ACCESS_TOKEN (Upstox Developer Apps > Analytics token)")
u = UpstoxLive(tok, s.upstox_base_url)
print("master loaded:", u._load_master(), "| equities:", len(u._eq or {}), "| indices:", len(u._idx), "| error:", u.last_error)
for sym in ("RELIANCE", "TCS", "INFY"):
    print(sym, "->", (u._eq or {}).get(sym))
print("stocks:", {k: (round(v.last, 2), None if v.change_pct is None else round(v.change_pct, 2)) for k, v in u.stock_snaps(["RELIANCE", "TCS", "INFY"]).items()}, "| error:", u.last_error)
print("indices:", {k: (round(v.last, 2), None if v.change_pct is None else round(v.change_pct, 2)) for k, v in u.index_snaps(["NIFTY 50", "BANK NIFTY", "INDIA VIX"]).items()}, "| error:", u.last_error)
print("bid/ask:", {k: v for k, v in u.last_bid_ask.items() if k in ("RELIANCE", "TCS", "INFY")})
try:
    d = u.candles("NSE", "RELIANCE", "1d", 30); print("daily candles:", len(d), d.index[-1], float(d["close"].iloc[-1]))
    n = u.index_candles("NIFTY 50", "1d", 30); print("nifty daily:", len(n), float(n["close"].iloc[-1]))
except Exception as e:
    print("candles FAILED:", e)

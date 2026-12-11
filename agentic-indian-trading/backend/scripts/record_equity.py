"""Standalone equity recorder (own process, like record_chain.py): 1m bars + bid/ask quotes for the universe, every session.
   python scripts/record_equity.py --once     # one pass + flush + quality report (smoke test, run in session)
   python scripts/record_equity.py            # runs until killed; sleeps outside the session
   python scripts/record_equity.py --universe ../universe/universe_wide_extra.txt
Read-only market-data calls. Needs the Groww data plan (or Angel One feed) configured in .env."""
import argparse, sys, time
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import ROOT, Settings
from app.market_data.factory import make_md
from app.recording.equity import EquityRecorder, equity_quality_report, load_universe
from app.recording.recorder import IST, Store

ap = argparse.ArgumentParser(); ap.add_argument("--once", action="store_true"); ap.add_argument("--universe", default=str(ROOT / "universe" / "universe.txt")); a = ap.parse_args()
syms = load_universe(Path(a.universe)); store = Store(ROOT / "data" / "history")
md = make_md(Settings())
rec = EquityRecorder(store, md.quotes, lambda s: md.candles(s, "1m", 1), syms)
if a.once:
    rec.tick(datetime.now(IST), force=True); rec.flush(datetime.now(IST))
    print(rec.stats); print(equity_quality_report(store, datetime.now(IST).date(), syms)); sys.exit()
HB = ROOT / "data" / "eqrecorder_heartbeat.json"
while True:
    now = datetime.now(IST); rec.tick(now); rec.heartbeat(HB, now); time.sleep(5)

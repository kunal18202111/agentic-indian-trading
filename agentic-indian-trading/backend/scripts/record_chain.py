"""Standalone daily recorder (run it as its own process, e.g. under launchd/systemd - NOT inside the trading app, so a trading-app
crash never loses data). Read-only: it holds a Groww client but only calls market-data/instrument endpoints.
   python scripts/record_chain.py            # runs until killed; sleeps outside the session
   python scripts/record_chain.py --once     # one snapshot + flush + quality report (smoke test)"""
import argparse, os, sys, time
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pandas as pd
from app.brokers.groww.broker import GrowwBroker, GrowwClient, login
from app.brokers.groww.fno import load_master
from app.config import ROOT
from app.recording.recorder import BarRecorder, ChainRecorder, Store, IST, quality_report, record_master

ap = argparse.ArgumentParser(); ap.add_argument("--once", action="store_true"); a = ap.parse_args()
store = Store(ROOT / "data" / "history")
cache = ROOT / "data" / "instruments.csv"
master = load_master(cache)
record_master(store, pd.read_csv(cache, low_memory=False))
g = login(os.environ["GROWW_API_KEY"], os.environ.get("GROWW_TOTP_SECRET", ""), os.environ.get("GROWW_API_SECRET", ""))
b = GrowwBroker(GrowwClient(g), master=master)
why = b.fno_ready()
if why:
    sys.exit("F&O data not available - recording would be empty: " + "; ".join(why))
rec = ChainRecorder(store, b.option_chain, master.expiries)
from app.config import Settings
from app.market_data.factory import make_md
md = make_md(Settings())                                  # same feed the app uses (Groww if configured, else NoData -> bars skipped)
bars = BarRecorder(store, lambda s: md.index_candles(s, "1m", 1), ["NIFTY 50", "BANK NIFTY", "INDIA VIX"])
now = datetime.now(IST)
if a.once:
    rec.tick(now, force=True); print("bars recorded:", bars.record(now), "bar errors:", bars.errors); print(rec.stats); print(quality_report(store, now.date())); sys.exit()
while True:
    now = datetime.now(IST)
    rec.tick(now)
    if rec.in_session(now) and now.second < 6:
        bars.record(now)
    time.sleep(5)

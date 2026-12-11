"""EMERGENCY FLATTEN - independent of the app, the database and the agent. Needs only the Groww credentials in the environment.
   python scripts/flatten.py            # DRY RUN: prints what it would cancel and close
   python scripts/flatten.py --yes      # does it: cancels open orders and OCOs, then closes every F&O option position with aggressive limits
Slippage can be large; getting flat is the point. After it runs, check the Groww app by hand."""
import argparse, os, sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.brokers.groww.broker import GrowwBroker, GrowwClient, login
from app.brokers.groww.fno import load_master
from app.config import ROOT
from app.optionsagent.emergency import flatten

ap = argparse.ArgumentParser(); ap.add_argument("--yes", action="store_true"); a = ap.parse_args()
g = login(os.environ["GROWW_API_KEY"], os.environ.get("GROWW_TOTP_SECRET", ""), os.environ.get("GROWW_API_SECRET", ""))
b = GrowwBroker(GrowwClient(g), master=load_master(ROOT / "data" / "instruments.csv"))
print(json.dumps(flatten(b, execute=a.yes), indent=1, default=str))
if not a.yes:
    print("\nDRY RUN. Re-run with --yes to execute.")

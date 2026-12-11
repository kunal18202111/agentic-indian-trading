"""Read-only F&O readiness check against the real Groww account. Places NO orders.
Run:  python scripts/groww_fno_check.py   (needs GROWW_* in the environment). Prints what is verified and what is not."""
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.brokers.groww.broker import GrowwBroker, GrowwClient, login
from app.brokers.groww.fno import load_master
from app.config import ROOT

g = login(os.environ["GROWW_API_KEY"], os.environ.get("GROWW_TOTP_SECRET", ""), os.environ.get("GROWW_API_SECRET", ""))
b = GrowwBroker(GrowwClient(g), master=load_master(ROOT / "data" / "instruments.csv"))
print("FNO ready problems:", b.fno_ready() or "none")
exp = b.master.expiries("NIFTY")[0]
ch = b.option_chain("NIFTY", exp.isoformat())
atm = min(ch.contracts, key=lambda c: abs(c.strike - ch.spot))
print("spot", ch.spot, "contracts", len(ch.contracts), "PCR", ch.pcr(), "ATM sample", atm)
ins = b.master.find("NIFTY", exp, atm.strike, "CE")
lot = ins.lot
print("margin probe (MIS, 1 lot, NOT placed):", b.margin_check([{"symbol": ins.symbol, "side": "BUY", "qty": lot, "price": atm.ltp}]))
b.fno_product = "NRML"
print("margin probe (NRML):", b.margin_check([{"symbol": ins.symbol, "side": "BUY", "qty": lot, "price": atm.ltp}]))

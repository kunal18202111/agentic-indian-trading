import sys, os, io, json
sys.path.insert(0, ".")
from tests.fake_groww import FakeGroww
import groww_broker as gb, live, risk, config
g = FakeGroww()
gb.login = lambda: g
class A: symbols=None; no_news=True; symbol="TCS"
config.WATCHLIST = ["RELIANCE","SBIN","TCS","INFY","ITC","LT","HDFCBANK","ICICIBANK","SBIN2","XYZ"]
live.cmd_scan(g, A)
props = json.load(open("proposals.json")); print("PROPOSALS:", [(p["symbol"],p["qty"]) for p in props])
sys.stdin = io.StringIO("yes\nyes\nyes\n")
live.cmd_execute(g, A)
live.cmd_monitor(g, A)
st = risk.load(); print("STATE:", list(st["positions"]))
A.symbol = list(st["positions"])[0] if st["positions"] else "TCS"
sys.stdin = io.StringIO("yes\n"); live.cmd_exit(g, A) if st["positions"] else None
print("CALLS:", [c[0] for c in g.calls])

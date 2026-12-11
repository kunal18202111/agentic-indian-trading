"""Standalone PAPER demo: buy one stock at the current (delayed) quote, watch it, sell at target / stop / time limit.
Uses a private PaperBroker, so it never touches the live paper-trading stats used for strategy validation.
Profit is NOT guaranteed: whatever the market does is what gets booked, after costs."""
import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.brokers.base import OrderRequest
from app.brokers.paper import PaperBroker
from app.market_data.factory import make_md

SYM = sys.argv[1] if len(sys.argv) > 1 else "SUNPHARMA"
QTY = int(sys.argv[2]) if len(sys.argv) > 2 else 10
MAX_MIN = int(sys.argv[3]) if len(sys.argv) > 3 else 12
md = make_md()
b = PaperBroker(lambda s: md.quotes(list(s)), 50_000.0, 0.05)
px = md.quotes([SYM])[SYM].ltp
stop, target = round(px * 0.997, 2), round(px * 1.005, 2)
print(f"BUY {QTY} {SYM} @ ~{px}  stop {stop}  target {target}  (paper)", flush=True)
b.place_order(OrderRequest(SYM, "BUY", QTY, "MARKET", tag="demobuy000001")); b.process()
pos = [p for p in b.positions() if p.symbol == SYM]
entry = pos[0].avg_price if pos else None
print("filled at", entry, "| cash", round(b.cash, 2), flush=True)
t0, why = time.time(), "time limit"
while entry and time.time() - t0 < MAX_MIN * 60:
    time.sleep(30)
    ltp = md.quotes([SYM])[SYM].ltp
    print(f"  ltp {ltp}  unrealised {round((ltp - entry) * QTY, 2)}", flush=True)
    if ltp >= target: why = "target hit"; break
    if ltp <= stop: why = "stop hit"; break
print("SELL reason:", why, flush=True)
b.place_order(OrderRequest(SYM, "SELL", QTY, "MARKET", tag="demosell00001")); b.process()
sells = [o for o in b.orders() if o.side == "SELL"]
print("sold at", sells[-1].avg_price, "| cash", round(b.cash, 2), "| NET P&L after costs", round(b.cash - 50_000, 2), flush=True)

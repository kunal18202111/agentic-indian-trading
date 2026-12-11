"""Paper broker: same methods intraday.py uses on groww_broker.Broker, but nothing leaves your Mac.
Fills at the quoted price plus slippage; charges approximate Indian delivery/intraday costs."""
import time

import store

SLIPPAGE_PCT = 0.05


def costs(side, qty, price, intraday=False):
    """Approximate brokerage+STT+exchange+SEBI+stamp+GST in Rs. Rates change: verify before trusting."""
    v = qty * price
    brokerage = min(20.0, v * 0.0003) if intraday else 0.0     # assumes Groww-style flat Rs20 cap
    stt = v * (0.00025 if intraday and side == "SELL" else 0.001 if not intraday else 0)
    exch = v * 0.0000345
    sebi = v * 0.000001
    stamp = v * (0.00003 if intraday else 0.00015) if side == "BUY" else 0
    gst = 0.18 * (brokerage + exch + sebi)
    return round(brokerage + stt + exch + sebi + stamp + gst, 2)


class PaperBroker:
    live = False

    def __init__(self, quote_fn):
        self.quote = quote_fn          # symbol -> last price (must be fresh; caller's job)
        self.positions = {}

    def ltp(self, symbol):
        return float(self.quote(symbol))

    def _fill(self, symbol, side, qty, limit):
        px = self.ltp(symbol)
        slip = px * SLIPPAGE_PCT / 100
        px = px + slip if side == "BUY" else px - slip
        ok = px <= limit if side == "BUY" else px >= limit
        oid = f"PAPER-{symbol}-{side}-{int(time.time()*1000)}"
        fees = costs(side, qty, px)
        store.log_order("PAPER", symbol, side, qty, round(px, 2), "FILLED" if ok else "REJECTED", oid, fees)
        print(f"[PAPER] {side} {qty} {symbol} @ {px:.2f} fees Rs{fees} -> {'FILLED' if ok else 'limit not met'}")
        return oid if ok else "DRY-NOFILL"

    def buy_limit(self, symbol, qty, price):
        return self._fill(symbol, "BUY", qty, price)

    def sell_limit(self, symbol, qty, price):
        return self._fill(symbol, "SELL", qty, price)

    def wait_fill(self, oid, timeout=0):
        return "FILLED" if oid.startswith("PAPER-") else "REJECTED"

    def cancel(self, oid): pass

    def stop_loss_gtt(self, symbol, qty, sl):
        print(f"[PAPER] stop-loss recorded for {symbol} qty {qty} trigger {sl}")
        store.audit("paper_sl", dict(symbol=symbol, qty=qty, sl=sl))
        return "DRY-GTT-" + symbol

    def cancel_gtt(self, gid): pass

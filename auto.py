"""Autonomous intraday trader for Groww. Runs 9:15-15:30 IST, decides buys AND sells, notifies you.

  python auto.py                 DRY RUN: full logic, orders only printed (default, safe)
  python auto.py --paper         simulated fills stored in agent.db, no Groww orders
  GROWW_LIVE=1 python auto.py --live    REAL MONEY (also needs config.MODE = "LIVE" and a typed acceptance)
  touch KILL                     stops new entries immediately; running positions are still managed
  touch FLATTEN                  exits every position the agent holds, then stops

The agent only manages positions IT opened (state.json). It never touches your other holdings.
Intraday (MIS): everything is closed by 15:10; Groww also auto-squares-off around 15:20.
Rules: intraday.signal() (VWAP/EMA/RSI/breakout/volume). Risk: risk.py + config.py limits.
"""
import argparse
import datetime as dt
import os
import time

import config
import intraday as it
import risk
import store

FLATTEN_AT = dt.time(15, 10)
POLL_SECS = 30
MAX_QUOTE_FAILS = 3


class Agent:
    def __init__(self, broker, symbols, mode):
        self.b, self.symbols, self.mode = broker, symbols, mode
        self.last_boundary = None
        self.fails = 0
        self.realised = 0.0
        self.halted = False

    # ---- helpers ----
    def say(self, title, msg):
        it.notify(f"[{self.mode}] {title}", msg)
        store.audit("notify", {"title": title, "msg": msg})

    def quote(self, sym):
        try:
            px = self.b.ltp(sym)
            if not px or px <= 0:
                raise ValueError("bad price")
            self.fails = 0
            return px
        except Exception as e:
            self.fails += 1
            print(f"quote failed {sym}: {e} ({self.fails}/{MAX_QUOTE_FAILS})")
            if self.fails == MAX_QUOTE_FAILS:
                self.say("DATA UNHEALTHY", "Quotes failing. No new entries until it recovers.")
            return None

    def healthy(self):
        return self.fails < MAX_QUOTE_FAILS and not self.halted

    # ---- entries ----
    def try_buy(self, sym, p):
        st = risk.load()
        if os.path.exists("FLATTEN") or not self.healthy():
            return
        price = self.quote(sym)
        if price is None:
            return
        ok, why = risk.check_new_order(st, sym, p["qty"], price, p["entry"])
        if not ok:
            print(f"{sym}: BUY skipped ({why})"); store.audit("skip", {"symbol": sym, "why": why}); return
        oid = self.b.buy_limit(sym, p["qty"], price * 1.002)
        if self.b.wait_fill(oid) != "FILLED":
            self.b.cancel(oid)
            self.say(f"{sym}: BUY not filled", "order cancelled"); return
        gtt = None
        try:
            gtt = self.b.stop_loss_gtt(sym, p["qty"], p["sl"])
        except Exception as e:
            print(f"GTT stop failed ({e}); relying on the agent's own stop. KEEP THIS PROGRAM RUNNING.")
        st["positions"][sym] = {"qty": p["qty"], "entry": price, "sl": p["sl"], "t1": p["t1"],
                                "t2": p["t2"], "gtt": gtt, "t1_hit": False}
        st["new_today"] += 1
        risk.save(st)
        self.say(f"BOUGHT {sym}", f"{p['qty']} @ ~{price:.2f} SL {p['sl']} T1 {p['t1']} T2 {p['t2']}"
                 + ("" if gtt else " | SOFTWARE STOP ONLY"))

    # ---- exits ----
    def sell_all(self, sym, reason):
        st = risk.load()
        pos = st["positions"].get(sym)
        if not pos:
            return
        price = self.quote(sym) or pos["entry"]
        if pos.get("gtt"):
            try: self.b.cancel_gtt(pos["gtt"])
            except Exception as e: print("cancel GTT failed:", e)
        self.b.sell_limit(sym, int(pos["qty"]), price * 0.997)
        pnl = (price - pos["entry"]) * pos["qty"]
        self.realised += pnl
        del st["positions"][sym]
        risk.save(st)
        self.say(f"SOLD {sym}", f"{reason} | ~{price:.2f} | P&L {pnl:+.0f} Rs | day realised {self.realised:+.0f}")

    def manage(self):
        """Every poll: stops, targets, daily-loss cap."""
        st = risk.load()
        ltp = {}
        for sym, pos in list(st["positions"].items()):
            px = self.quote(sym)
            if px is None:
                continue
            ltp[sym] = px
            if px <= pos["sl"]:
                self.sell_all(sym, "stop-loss hit")
            elif px >= pos["t2"]:
                self.sell_all(sym, "target 2 hit")
            elif px >= pos["t1"] and not pos["t1_hit"]:
                pos["t1_hit"], pos["sl"] = True, max(pos["sl"], pos["entry"])   # trail stop to breakeven
                risk.save(st)
                self.say(f"{sym} T1 reached", f"stop moved to breakeven {pos['sl']:.2f}; riding to T2 {pos['t2']}")
        st = risk.load()
        if ltp and risk.daily_loss_hit(st, ltp) or self.realised <= -config.CAPITAL * config.DAILY_LOSS_PCT / 100:
            self.halted = True
            open(risk.KILL, "a").close()
            self.say("DAILY LOSS CAP HIT", "Closing everything and stopping new trades today.")
            for sym in list(st["positions"]):
                self.sell_all(sym, "daily loss cap")

    # ---- scanning ----
    def scan(self):
        if not self.healthy() or os.path.exists(risk.KILL):
            return
        held = {k: {"sl": v["sl"], "t1": v["t1"]} for k, v in risk.load()["positions"].items()}
        it.run_once(sorted(set(self.symbols) | set(held)), False, held, auto=self)

    def flatten(self, reason):
        for sym in list(risk.load()["positions"]):
            self.sell_all(sym, reason)

    # ---- restart safety ----
    def reconcile(self):
        """After a restart: compare our state.json with what the broker says we hold. Warn on mismatch."""
        mine = set(risk.load()["positions"])
        g = getattr(self.b, "g", None)
        if g is None or not getattr(self.b, "live", False):
            if mine:
                print(f"Resuming with positions from state.json: {sorted(mine)}")
            return
        try:
            r = g.get_positions_for_user(segment=g.SEGMENT_CASH)
            rows = r.get("positions", []) if isinstance(r, dict) else r
            theirs = {x.get("trading_symbol") for x in rows
                      if float(x.get("quantity", 0) or 0) != 0}
        except Exception as e:
            self.say("RECONCILE FAILED", f"could not read Groww positions ({e}). Check the app manually.")
            return
        if mine - theirs or (theirs - mine):
            self.say("POSITION MISMATCH", f"agent thinks {sorted(mine)}, Groww shows {sorted(theirs)}. "
                     "Check the app. New entries paused until you restart after fixing.")
            self.halted = True

    # ---- main loop ----
    def run(self):
        self.reconcile()
        self.say("AGENT STARTED", f"watching {len(self.symbols)} stocks, capital Rs {config.CAPITAL:,}")
        done_today, last_beat = False, time.time()
        while True:
            now = dt.datetime.now(it.IST)
            if it.market_open(now) and time.time() - last_beat > 3600:
                last_beat = time.time()
                self.say("HEARTBEAT", f"alive. open: {sorted(risk.load()['positions'])} realised {self.realised:+.0f}")
            if not it.market_open(now):
                if now.time() > it.CLOSE and not done_today:
                    self.flatten("market closed"); done_today = True
                    self.say("DAY DONE", f"realised P&L {self.realised:+.0f} Rs. See agent.db for the log.")
                time.sleep(60); continue
            done_today = False
            if os.path.exists("FLATTEN"):
                self.flatten("FLATTEN file"); os.remove("FLATTEN"); self.halted = True
            self.manage()
            if now.time() >= FLATTEN_AT:
                self.flatten("intraday square-off")
            else:
                boundary = now.replace(minute=now.minute - now.minute % 15, second=0, microsecond=0)
                if boundary != self.last_boundary and (now - boundary).seconds >= 10:
                    self.last_boundary = boundary
                    self.scan()
            time.sleep(POLL_SECS)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="*")
    ap.add_argument("--paper", action="store_true")
    ap.add_argument("--live", action="store_true")
    a = ap.parse_args()
    symbols = a.symbols or config.WATCHLIST
    live = a.live
    if live:
        if os.getenv("GROWW_LIVE") != "1" or config.MODE != "LIVE":
            raise SystemExit('LIVE needs env GROWW_LIVE=1 AND config.MODE = "LIVE". Refusing.')
        print(f"REAL ORDERS with capital Rs {config.CAPITAL:,}, max loss/day "
              f"Rs {config.CAPITAL*config.DAILY_LOSS_PCT/100:,.0f}.")
        ans = os.getenv("GROWW_ACCEPT") or input('Type exactly "I ACCEPT REAL ORDERS": ')
        if ans.strip() != "I ACCEPT REAL ORDERS":
            raise SystemExit("Not confirmed.")
    elif os.getenv("GROWW_LIVE") == "1":
        raise SystemExit("GROWW_LIVE=1 is set but --live was not given. Refusing to guess.")

    if a.paper:
        import paper
        it.G = None
        broker = paper.PaperBroker(lambda s: float(it.fetch15(s).close.iloc[-1])); mode = "PAPER"
    else:
        import groww_broker as gb
        g = gb.login()
        it.G = g
        broker = gb.Broker(g, live=live, product="MIS"); mode = "LIVE" if live else "DRY RUN"
    agent = Agent(broker, symbols, mode)
    try:
        agent.run()
    except KeyboardInterrupt:
        agent.say("AGENT STOPPED", f"by you. Open positions stay open: {sorted(risk.load()['positions'])}")
    except Exception as e:
        agent.say("AGENT CRASHED", f"{type(e).__name__}: {e}. Open positions: "
                  f"{sorted(risk.load()['positions'])}. CHECK GROWW NOW.")
        raise


if __name__ == "__main__":
    main()

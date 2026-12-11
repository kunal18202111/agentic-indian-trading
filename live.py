"""Live workflow on Groww. Dry run unless GROWW_LIVE=1.

  python live.py scan --screen   (recommended) screen universe.txt, then BUY rules
  python live.py scan        after market close: find BUY setups, save proposals.json
  python live.py execute     next morning ~9:20: confirm each trade, place order + SL
  python live.py monitor     show open positions, P&L, alerts (run every few minutes)
  python live.py exit TCS    cancel its stop-loss and sell (asks to confirm)
  touch KILL                 stops all new orders immediately

Swing trades (delivery/CNC) on daily candles. Every order needs your typed 'yes'.
"""
import argparse
import json
import math
import sys
import time

import pandas as pd

import config
import groww_broker as gb
import indicators
import news
import risk
import signals


def cmd_scan(g, a):
    frames = {}

    def get(sym):
        if sym not in frames:
            frames[sym] = gb.fetch_daily(g, sym, days=450 if a.screen else 800)
        return frames[sym]

    if a.screen:
        import screener
        uni = screener.load_universe()
        print(f"Screening {len(uni)} stocks (fetching daily data)...")
        for sym in uni:
            try:
                get(sym)
            except Exception as e:
                print(f"{sym}: skipped ({e})")
        top = screener.screen(frames, a.top)
        print(f"\n{len(top)} passed liquidity + uptrend filters. Top by momentum:")
        print(top[["turnover_cr", "ret3", "ret6", "rsi", "mom"]].astype(float)
              .round(2).to_string())
        symbols = list(top.index)
    else:
        symbols = a.symbols or config.WATCHLIST

    props = []
    print()
    for sym in symbols:
        try:
            d = indicators.add_all(get(sym))
            n_score, why, _ = (0, "", []) if a.no_news else news.sentiment(sym)
            r = signals.analyze(d, n_score, config.CAPITAL)
        except Exception as e:
            print(f"{sym}: skipped ({e})")
            continue
        print(f"{sym:12s} {r['action']:10s} score {r['total']:+.0f}  close {r['close']}")
        if r["action"] == "BUY" and r["plan"] and r["plan"]["qty"] >= 1:
            props.append({"symbol": sym, "score": r["total"], "why": why,
                          "asof": str(d.index[-1].date()), **r["plan"]})
    props.sort(key=lambda p: -p["score"])
    json.dump(props, open("proposals.json", "w"), indent=2)
    print(f"\n{len(props)} proposal(s) saved to proposals.json")


def cmd_execute(g, a):
    b = gb.Broker(g)
    print("MODE:", "LIVE (real money)" if b.live else "DRY RUN")
    try:
        props = json.load(open("proposals.json"))
    except FileNotFoundError:
        sys.exit("No proposals.json. Run scan first.")
    s = risk.load()
    for p in props:
        sym = p["symbol"]
        price = b.ltp(sym)
        ok, why = risk.check_new_order(s, sym, p["qty"], price, p["entry"])
        print(f"\n{sym}: planned {p['entry']}, now {price}, SL {p['sl']}, "
              f"T1 {p['t1']}, qty {p['qty']}, risk Rs {p['risk_inr']}  [{why}]")
        if not ok:
            continue
        if input("Place this trade? type yes: ").strip().lower() != "yes":
            continue
        oid = b.buy_limit(sym, p["qty"], price * 1.002)   # small buffer to fill
        st = b.wait_fill(oid)
        if st != "FILLED":
            print(f"Buy not filled ({st}). Cancelling.")
            b.cancel(oid)
            continue
        try:
            gtt = b.stop_loss_gtt(sym, p["qty"], p["sl"])
        except Exception as e:
            print(f"!!! STOP-LOSS FAILED for {sym}: {e}\n"
                  f"!!! Place the stop-loss manually in the Groww app NOW.")
            gtt = None
        s["positions"][sym] = {"qty": p["qty"], "entry": price, "sl": p["sl"],
                               "t1": p["t1"], "t2": p["t2"], "gtt": gtt}
        s["new_today"] += 1
        risk.save(s)
        print(f"{sym}: position recorded.")


def cmd_monitor(g, a):
    b = gb.Broker(g)
    s = risk.load()
    if not s["positions"]:
        print("No open positions.")
        return
    ltp, rows = {}, []
    for sym, p in s["positions"].items():
        ltp[sym] = b.ltp(sym)
        pnl = (ltp[sym] - p["entry"]) * p["qty"]
        note = ""
        if ltp[sym] >= p["t1"]:
            note = "TARGET 1 reached: consider `exit`"
        if ltp[sym] <= p["sl"] * 1.01:
            note = "near stop-loss"
        rows.append({"symbol": sym, "qty": p["qty"], "entry": p["entry"],
                     "ltp": ltp[sym], "pnl": round(pnl, 2), "sl": p["sl"], "note": note})
    print(pd.DataFrame(rows).to_string(index=False))
    if risk.daily_loss_hit(s, ltp):
        open(risk.KILL, "w").write("daily loss cap hit")
        print("\nDAILY LOSS CAP HIT. KILL file created: no new orders.")


def cmd_exit(g, a):
    b = gb.Broker(g)
    s = risk.load()
    p = s["positions"].get(a.symbol.upper())
    if not p:
        sys.exit("No such open position in state.json")
    price = b.ltp(a.symbol.upper())
    print(f"Sell {p['qty']} {a.symbol.upper()} near {price} (entry {p['entry']})")
    if input("Type yes to cancel its stop-loss and sell: ").strip().lower() != "yes":
        return
    if p.get("gtt"):
        b.cancel_gtt(p["gtt"])
    b.sell_limit(a.symbol.upper(), p["qty"], price * 0.998)
    del s["positions"][a.symbol.upper()]
    risk.save(s)
    print("Sell order sent. Check it filled in the Groww app.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["scan", "execute", "monitor", "exit"])
    ap.add_argument("symbol", nargs="?")
    ap.add_argument("--symbols", nargs="*")
    ap.add_argument("--no-news", action="store_true")
    ap.add_argument("--screen", action="store_true",
                    help="screen universe.txt first, then run BUY rules on the top")
    ap.add_argument("--top", type=int, default=config.SCREEN_TOP)
    a = ap.parse_args()
    g = gb.login()
    {"scan": cmd_scan, "execute": cmd_execute,
     "monitor": cmd_monitor, "exit": cmd_exit}[a.cmd](g, a)


if __name__ == "__main__":
    main()

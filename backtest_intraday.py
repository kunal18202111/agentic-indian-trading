"""Backtest of the 15-minute intraday rules, mirroring auto.py.

  python backtest_intraday.py                         config.WATCHLIST, last ~60 days (Yahoo 15m limit)
  python backtest_intraday.py --symbols TCS INFY --max-new 5
  python backtest_intraday.py --universe 40           first 40 names of universe.txt

Realism rules (no look-ahead): signal uses a completed bar; entry fills at the NEXT bar's open plus
slippage; if stop and target are both inside one bar the STOP is assumed first; T1 moves the stop to
breakeven from the next bar; everything is closed at the 15:00 bar open; costs on both sides.
Results are split into in-sample (first 60% of days) and out-of-sample (last 40%), and compared with a
random-entry baseline using the same exits, to show whether the signal beats noise.
"""
import argparse
import datetime as dt
import random

import numpy as np
import pandas as pd

import config
import intraday as it
import paper

SLIP = paper.SLIPPAGE_PCT / 100
FLAT = dt.time(15, 0)


def load(symbols):
    out = {}
    for s in symbols:
        try:
            out[s] = it.add_intraday(it.fetch15(s, period="59d"))
        except Exception as e:
            print(f"{s}: skipped ({e})")
    return out


def plan_from(d_slice, random_mode, rng, rate):
    """Return a plan dict for a BUY at this bar's close, or None."""
    if random_mode:
        r = d_slice.iloc[-1]
        if d_slice.index[-1].time() >= it.NO_NEW_AFTER or rng.random() > rate or pd.isna(r.atr):
            return None
        sl = min(float(r.close) - it.SL_ATR * float(r.atr), float(d_slice.low.tail(6).min()))
        risk = float(r.close) - sl
        if risk <= 0:
            return None
        qty = int(min(config.CAPITAL * config.RISK_PER_TRADE_PCT / 100 / risk,
                      config.CAPITAL * config.MAX_POSITION_PCT / 100 / r.close))
        return {"entry": float(r.close), "sl": sl, "t1": r.close + it.T1_R * risk,
                "t2": r.close + it.T2_R * risk, "qty": qty}
    if len(d_slice) < 30 or pd.isna(d_slice.iloc[-1].vol_avg) or pd.isna(d_slice.iloc[-1].hh20):
        return None
    sig = it.signal(d_slice)
    return sig["plan"] if sig["action"] == "BUY" else None


def run(frames, max_new, random_mode=False, rate=0.02, seed=1):
    rng = random.Random(seed)
    idx = sorted(set().union(*[set(d.index) for d in frames.values()]))
    pos, pending, trades = {}, {}, []
    day, new_today, day_pnl, halted = None, 0, 0.0, False
    cap_loss = config.CAPITAL * config.DAILY_LOSS_PCT / 100

    def close_trade(sym, px, ts, why):
        nonlocal day_pnl
        p = pos.pop(sym)
        px *= (1 - SLIP)
        pnl = (px - p["fill"]) * p["qty"]
        fees = p["fees"] + paper.costs("SELL", p["qty"], px, intraday=True)
        trades.append({"sym": sym, "in": p["ts"], "out": ts, "qty": p["qty"], "entry": p["fill"],
                       "exit": px, "gross": pnl, "fees": fees, "net": pnl - fees, "why": why})
        day_pnl += pnl - fees

    for ts in idx:
        if ts.date() != day:
            day, new_today, day_pnl, halted = ts.date(), 0, 0.0, False
        for sym, d in frames.items():
            if ts not in d.index:
                continue
            bar = d.loc[ts]
            # 1) fill pending entry at this bar's open
            if sym in pending:
                p = pending.pop(sym)
                fill = float(bar.open) * (1 + SLIP)
                if (not halted and new_today < max_new and len(pos) < config.MAX_OPEN and sym not in pos
                        and p["sl"] < fill < p["t1"] and p["qty"] >= 1
                        and ts.time() < FLAT):
                    pos[sym] = {**p, "fill": fill, "ts": ts, "t1_hit": False,
                                "fees": paper.costs("BUY", p["qty"], fill, intraday=True)}
                    new_today += 1
            # 2) manage open position on this bar
            if sym in pos:
                p = pos[sym]
                if ts.time() >= FLAT:
                    close_trade(sym, float(bar.open), ts, "square-off")
                elif bar.low <= p["sl"]:
                    close_trade(sym, min(float(bar.open), p["sl"]), ts, "stop")
                elif bar.high >= p["t2"]:
                    close_trade(sym, max(float(bar.open), p["t2"]), ts, "t2")
                elif bar.high >= p["t1"] and not p["t1_hit"]:
                    p["t1_hit"], p["sl"] = True, max(p["sl"], p["fill"])
        if day_pnl <= -cap_loss and not halted:
            halted = True
            for sym in list(pos):
                close_trade(sym, float(frames[sym].loc[ts].close) if ts in frames[sym].index else pos[sym]["fill"], ts, "daily cap")
        # 3) signals on completed bars -> pending for next bar
        if not halted:
            for sym, d in frames.items():
                if ts not in d.index or sym in pos or sym in pending:
                    continue
                i = d.index.get_loc(ts)
                pl = plan_from(d.iloc[:i + 1], random_mode, rng, rate)
                if pl and pl["qty"] >= 1:
                    pending[sym] = pl
    return pd.DataFrame(trades)


def stats(t, label):
    if t.empty:
        print(f"{label:14s} no trades"); return
    t = t.sort_values("out")
    w, l = t[t.net > 0], t[t.net <= 0]
    daily = t.groupby(t.out.dt.date).net.sum()
    eq = daily.cumsum()
    dd = (eq - eq.cummax()).min()
    pf = w.net.sum() / abs(l.net.sum()) if len(l) and l.net.sum() != 0 else float("inf")
    sharpe = daily.mean() / daily.std() * np.sqrt(250) if len(daily) > 2 and daily.std() > 0 else float("nan")
    print(f"{label:14s} trades {len(t):4d} | win {len(w)/len(t):5.1%} | avg win {w.net.mean() if len(w) else 0:8.0f} "
          f"avg loss {l.net.mean() if len(l) else 0:8.0f} | PF {pf:5.2f} | expectancy {t.net.mean():7.1f} | "
          f"net {t.net.sum():9.0f} (fees {t.fees.sum():6.0f}) | maxDD {dd:8.0f} | daily Sharpe {sharpe:5.2f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="*")
    ap.add_argument("--universe", type=int, default=0)
    ap.add_argument("--max-new", type=int, default=5, help="new trades per day (config default is %d)" % config.MAX_NEW_PER_DAY)
    a = ap.parse_args()
    syms = a.symbols or config.WATCHLIST
    if a.universe:
        syms = [x.strip() for x in open("universe.txt") if x.strip() and not x.startswith("#")][:a.universe]
    frames = load(syms)
    days = sorted({ts.date() for d in frames.values() for ts in d.index})
    print(f"{len(frames)} stocks, {days[0]} to {days[-1]} ({len(days)} trading days), capital Rs {config.CAPITAL:,}, "
          f"risk/trade {config.RISK_PER_TRADE_PCT}%, max {a.max_new} new/day\n")
    t = run(frames, a.max_new)
    cut = days[int(len(days) * 0.6)]
    stats(t, "ALL")
    stats(t[t.out.dt.date < cut] if not t.empty else t, "in-sample")
    stats(t[t.out.dt.date >= cut] if not t.empty else t, "out-of-sample")
    base = []
    for seed in range(1, 6):
        b = run(frames, a.max_new, random_mode=True, seed=seed)
        base.append(b.net.sum() if not b.empty else 0)
    print(f"\nrandom-entry baseline (same exits/costs, 5 seeds): net Rs {np.mean(base):.0f} "
          f"(range {min(base):.0f} to {max(base):.0f})")
    if not t.empty:
        print("\nexit reasons:", t.why.value_counts().to_dict())
        t.to_csv("backtest_trades.csv", index=False)
        print("trades saved to backtest_trades.csv")
    print("\nSmall sample + one market regime = weak evidence. Not a guarantee of future results.")


if __name__ == "__main__":
    main()

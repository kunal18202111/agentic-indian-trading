"""Simple backtest of the technical rules (news excluded).
Enter next day open when tech score >= threshold; exit at SL, 2R target,
or after MAX_HOLD days. Includes a flat cost per round trip.
Usage: python backtest.py --symbols TCS INFY RELIANCE
       python backtest.py --demo
"""
import argparse

import numpy as np
import pandas as pd

import config
import data
import indicators
import signals

MAX_HOLD = 15
COST_PCT = 0.15   # brokerage + taxes + slippage per round trip, rough


def run(df: pd.DataFrame, threshold=config.BUY_SCORE):
    d = indicators.add_all(df)
    sc = signals.score_frame(d)
    trades, i = [], 210
    while i < len(d) - 2:
        if sc.iloc[i] >= threshold:
            entry = d.open.iloc[i + 1]
            risk = config.ATR_SL_MULT * d.atr.iloc[i]
            sl, tgt = entry - risk, entry + 2 * risk
            exit_px, j = d.close.iloc[min(i + 1 + MAX_HOLD, len(d) - 1)], i + 1
            for j in range(i + 1, min(i + 1 + MAX_HOLD, len(d))):
                if d.low.iloc[j] <= sl:        # assume SL hit first if both
                    exit_px = sl
                    break
                if d.high.iloc[j] >= tgt:
                    exit_px = tgt
                    break
            r = (exit_px - entry) / risk - (COST_PCT / 100 * entry) / risk
            trades.append(r)
            i = j + 1
        else:
            i += 1
    return trades


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="*", default=config.WATCHLIST)
    ap.add_argument("--demo", action="store_true")
    a = ap.parse_args()

    allr = []
    for sym in a.symbols:
        try:
            df = data.demo(sym) if a.demo else data.fetch(sym, period="5y")
            t = run(df)
        except Exception as e:
            print(f"{sym}: skipped ({e})")
            continue
        allr += t
        if t:
            print(f"{sym:12s} trades {len(t):3d}  win% {np.mean(np.array(t) > 0)*100:5.1f}"
                  f"  avg R {np.mean(t):+.2f}")
    if allr:
        r = np.array(allr)
        print(f"\nALL: trades {len(r)}  win% {np.mean(r > 0)*100:.1f}  "
              f"avg R {r.mean():+.2f}  total R {r.sum():+.1f}")
        print("Avg R > 0 after costs on real multi-year data is the minimum bar "
              "before paper trading.")
    else:
        print("No trades generated.")


if __name__ == "__main__":
    main()

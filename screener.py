"""Screener: narrows a big universe (e.g. Nifty 100/200) to the strongest, liquid,
uptrending stocks. Only these then go through the BUY rules.

Steps: 1) liquidity filter  2) uptrend filter  3) rank by momentum vs the others.
"""
import os

import pandas as pd

import config
import indicators


def load_universe(path: str = "universe.txt") -> list[str]:
    if not os.path.exists(path):
        raise FileNotFoundError(
            f"{path} not found. Put one NSE symbol per line (e.g. from NSE's "
            "Nifty 200 constituents CSV), or use the default universe.txt.")
    out = []
    for line in open(path):
        s = line.split("#")[0].strip().upper()
        if s:
            out.append(s)
    return list(dict.fromkeys(out))


def stats(df: pd.DataFrame) -> dict | None:
    """Per-stock numbers used by the filters. Needs ~210+ daily bars."""
    if len(df) < 210:
        return None
    d = indicators.add_all(df)
    last = d.iloc[-1]
    turnover_cr = (d.close * d.volume).tail(20).mean() / 1e7      # Rs crore/day
    ret3 = d.close.iloc[-1] / d.close.iloc[-64] - 1               # ~3 months
    ret6 = d.close.iloc[-1] / d.close.iloc[-127] - 1              # ~6 months
    return {
        "turnover_cr": float(turnover_cr),
        "uptrend": bool(last.close > last.ema50 > last.ema200),
        "ret3": float(ret3), "ret6": float(ret6),
        "rsi": float(last.rsi),
        # skip stocks that already ran too far above the 50-day (late entries)
        "extended": bool(last.close > last.ema50 * 1.15),
    }


def screen(frames: dict[str, pd.DataFrame], top: int | None = None):
    """Returns a ranked DataFrame of stocks that pass all filters."""
    top = top or config.SCREEN_TOP
    rows = {}
    for sym, df in frames.items():
        s = stats(df)
        if s:
            rows[sym] = s
    if not rows:
        return pd.DataFrame()
    t = pd.DataFrame(rows).T
    # momentum rank is relative to the whole universe (percentile 0..1)
    t["mom"] = (t["ret3"].astype(float).rank(pct=True)
                + t["ret6"].astype(float).rank(pct=True)) / 2
    ok = ((t["turnover_cr"].astype(float) >= config.MIN_TURNOVER_CR)
          & t["uptrend"].astype(bool)
          & ~t["extended"].astype(bool)
          & (t["rsi"].astype(float) < 80))
    return t[ok].sort_values("mom", ascending=False).head(top)

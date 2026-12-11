"""Breakout radar: scans a wide universe in parallel on 5-minute bars and ranks stocks that are breaking OUT (up) or
breaking DOWN right now, with the evidence for each. Research/ranking only: it never places an order by itself."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pandas as pd

from ..strategies import indicators as ind

ROOT = Path(__file__).resolve().parents[3]          # .../agentic-indian-trading
FILES = [ROOT / "universe" / "universe.txt", ROOT / "universe" / "universe_wide_extra.txt"]
LOOK = 6                                             # bars (30 min) the breakout must clear
SLOW = 12                                            # bars (60 min) of range used as context


def universe() -> List[str]:
    out: List[str] = []
    for f in FILES:
        if f.exists():
            out += [l.strip() for l in open(f) if l.strip() and not l.startswith("#")]
    return list(dict.fromkeys(out))


def fetch(symbols: List[str], md) -> Dict[str, pd.DataFrame]:
    """5-minute bars per symbol from the configured live feed (no delayed fallback). Missing symbols are skipped."""
    out: Dict[str, pd.DataFrame] = {}
    for s in symbols:
        try:
            d = md.candles(s, "5m", 5)
            if len(d) >= 60:
                out[s] = d
        except Exception:
            continue
    return out


def analyse(sym: str, raw: pd.DataFrame) -> Dict[str, Any] | None:
    d = ind.add_all(raw)
    day = d.index.date == d.index[-1].date()
    t = d[day]
    if len(t) < 3:                                     # need at least 15 minutes of today's session
        return None
    last = t.iloc[-1]
    prev = d.iloc[:-1]                                 # the look-back may reach into yesterday's last bars early in the session
    c = float(last["close"])
    hi30, lo30 = float(prev["high"].tail(LOOK).max()), float(prev["low"].tail(LOOK).min())
    hi60, lo60 = float(prev["high"].tail(SLOW).max()), float(prev["low"].tail(SLOW).min())
    vwap, e9, e20, e50 = (float(last[k]) for k in ("vwap", "ema9", "ema20", "ema50"))
    rsi = float(last["rsi"]) if "rsi" in last and not np.isnan(last["rsi"]) else 50.0
    vol3 = float(t["volume"].tail(3).mean())
    vol_avg = float(d["volume"].tail(300).mean()) or 1.0
    rvol = vol3 / vol_avg
    chg = (c / float(t["open"].iloc[0]) - 1) * 100
    atr = float(last["atr"]) if "atr" in last and not np.isnan(last["atr"]) else c * 0.005
    up = [("breaks the last-30-min high", c > hi30), ("above VWAP", c > vwap), ("EMA9>EMA20", e9 > e20),
          ("above EMA50", c > e50), ("volume rising (rvol>=1.2)", rvol >= 1.2), ("RSI 55-78", 55 <= rsi <= 78)]
    dn = [("breaks the last-30-min low", c < lo30), ("below VWAP", c < vwap), ("EMA9<EMA20", e9 < e20),
          ("below EMA50", c < e50), ("volume rising (rvol>=1.2)", rvol >= 1.2), ("RSI 22-45", 22 <= rsi <= 45)]
    su, sd = sum(ok for _, ok in up), sum(ok for _, ok in dn)
    side = "UP" if su >= 5 and up[0][1] else "DOWN" if sd >= 5 and dn[0][1] else None
    near = "UP" if su >= 4 and c > hi30 * 0.998 else "DOWN" if sd >= 4 and c < lo30 * 1.002 else None
    checks = up if (side or near) == "UP" else dn
    stop = (min(lo30, c - 1.0 * atr) if (side or near) == "UP" else max(hi30, c + 1.0 * atr))
    risk = abs(c - stop)
    return {"symbol": sym, "side": side, "near": None if side else near, "price": round(c, 2), "chg_pct": round(chg, 2),
            "rvol": round(rvol, 2), "rsi": round(rsi, 1), "score": int(max(su, sd)), "vwap": round(vwap, 2),
            "breakout_level": round(hi30 if (side or near) == "UP" else lo30, 2), "stop": round(stop, 2),
            "risk_pct": round(risk / c * 100, 2) if c else None,
            "passed": [n for n, ok in checks if ok], "failed": [n for n, ok in checks if not ok],
            "bar": str(t.index[-1])}


def scan(symbols: List[str] | None = None, md=None) -> Dict[str, Any]:
    syms = symbols or universe()
    frames = fetch(syms, md)
    rows = []
    for s, df in frames.items():
        try:
            r = analyse(s, df)
        except Exception:
            r = None
        if r:
            rows.append(r)
    ups = sorted([r for r in rows if r["side"] == "UP"], key=lambda r: (-r["score"], -r["rvol"]))
    dns = sorted([r for r in rows if r["side"] == "DOWN"], key=lambda r: (-r["score"], -r["rvol"]))
    near = sorted([r for r in rows if r["near"]], key=lambda r: -r["score"])
    adv = sum(r["chg_pct"] > 0 for r in rows)
    return {"scanned": len(rows), "requested": len(syms), "advancing_pct": round(adv / len(rows) * 100) if rows else None,
            "breakout_up": ups, "breakdown": dns, "near": near[:15],
            "as_of": max((r["bar"] for r in rows), default=None)}

"""The 'hand review': what a senior trader does at the screen before pressing buy or sell.

For one instrument and one intended direction it (1) reads the chart bar by bar: swing structure, EMA stack, VWAP,
RSI / MACD / ADX / Bollinger / Supertrend, volume, candles, distance to the next support or resistance, how stretched
price already is; (2) writes down what each indicator says; (3) draws the chart with every level and indicator marked;
(4) gives a verdict. Only GO may become a trade. Pure functions plus a small file store; nothing here places an order.
"""
from __future__ import annotations

import html
import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from ..agents import confirm
from ..strategies import indicators as ind

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[3]
STORE = ROOT / "research" / "reviews"
PASS, WARN, FAIL, NA = "PASS", "WARN", "FAIL", "N/A"
CRITICAL = {"Swing structure", "Trend stack", "VWAP", "Supertrend", "Not chasing", "Room to run", "Reward : risk", "15m confirmation"}
GO_SCORE = 68.0
ROOM_FAIL, ROOM_PASS = 0.8, 1.5      # room-to-run (ATRs to the next wall): below FAIL = fail, below PASS = warn (tuned only with replay evidence)
RR_FAIL, RR_PASS = 1.0, 1.5          # reward:risk likewise
SOFT_RR_SCORE = 78.0      # lower-bar entry: allowed when ONLY 'Reward : risk' fails and the score is at least this (tagged, and sized at one lot by the options engine)


def _c(check: str, status: str, why: str) -> Dict[str, str]:
    return {"check": check, "status": status, "why": why}


def _swings(df: pd.DataFrame, k: int = 2) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    hi, lo = df["high"].values, df["low"].values
    sh, sl = [], []
    for i in range(k, len(df) - k):
        if hi[i] == hi[i - k:i + k + 1].max() and hi[i] > hi[i - 1]:
            sh.append((i, float(hi[i])))
        if lo[i] == lo[i - k:i + k + 1].min() and lo[i] < lo[i - 1]:
            sl.append((i, float(lo[i])))
    return sh, sl


def analyse(df5: pd.DataFrame, direction: str, daily: Optional[pd.DataFrame] = None, plan: Optional[Dict[str, float]] = None,
            label: str = "") -> Dict[str, Any]:
    """direction: 'UP' (call / long) or 'DOWN' (put / short). plan: optional {entry, stop, target} in PRICE terms."""
    up = direction == "UP"
    d = ind.add_all(df5).dropna(subset=["ema20", "rsi", "atr"]).copy()
    if len(d) < 30:
        raise ValueError("not enough bars for a review")
    last, prev = d.iloc[-1], d.iloc[-2]
    px, atr = float(last["close"]), max(float(last["atr"]), 1e-9)
    sgn = 1 if up else -1
    ch: List[Dict[str, str]] = []
    notes: List[str] = []

    # 1. swing structure: are the last two swing highs / lows stepping the way we want?
    sh, sl = _swings(d.tail(90).reset_index(drop=True))
    if len(sh) >= 2 and len(sl) >= 2:
        hh, hl = sh[-1][1] > sh[-2][1], sl[-1][1] > sl[-2][1]
        lh, ll = sh[-1][1] < sh[-2][1], sl[-1][1] < sl[-2][1]
        if (up and hh and hl) or (not up and lh and ll):
            ch.append(_c("Swing structure", PASS, f"{'higher highs and higher lows' if up else 'lower highs and lower lows'} (last swing high {sh[-1][1]:.2f} vs {sh[-2][1]:.2f}, low {sl[-1][1]:.2f} vs {sl[-2][1]:.2f})"))
        elif (up and (lh and ll)) or (not up and (hh and hl)):
            ch.append(_c("Swing structure", FAIL, f"swings step the OTHER way ({'lower highs and lows' if up else 'higher highs and lows'}): the structure disagrees with the trade"))
        else:
            ch.append(_c("Swing structure", WARN, "mixed swings (one leg confirms, one does not): a transition, not a clean trend"))
    else:
        ch.append(_c("Swing structure", WARN, "too few swings today to judge structure"))

    # 2. trend stack
    e9, e20, e50 = float(last["ema9"]), float(last["ema20"]), float(last["ema50"]) if not math.isnan(float(last["ema50"])) else float(last["ema20"])
    full = (e9 > e20 > e50 and px > e9) if up else (e9 < e20 < e50 and px < e9)
    part = (e9 > e20 and px > e20) if up else (e9 < e20 and px < e20)
    ch.append(_c("Trend stack", PASS if full else WARN if part else FAIL,
                 f"price {px:.2f}, EMA9 {e9:.2f}, EMA20 {e20:.2f}, EMA50 {e50:.2f}: " +
                 ("fully stacked with the trade" if full else "EMA9/EMA20 agree but EMA50 lags" if part else "EMAs do not support this direction")))

    # 3. VWAP
    vw = float(last["vwap"]); vsl = float(last.get("vwap_slope", 0) or 0)
    side_ok = px > vw if up else px < vw
    slope_ok = vsl > 0 if up else vsl < 0
    ch.append(_c("VWAP", PASS if side_ok and slope_ok else WARN if side_ok else FAIL,
                 f"price is {'above' if px > vw else 'below'} VWAP {vw:.2f} ({(px / vw - 1) * 100:+.2f}%), VWAP is {'rising' if vsl > 0 else 'falling' if vsl < 0 else 'flat'}"))

    # 4. supertrend
    stdir = int(last["st_dir"])
    ch.append(_c("Supertrend", PASS if stdir == sgn else FAIL, f"Supertrend is {'UP' if stdir == 1 else 'DOWN'} (line {float(last['st_line']):.2f})"))

    # 5. momentum: RSI zone + slope, MACD histogram
    rsi, rsi_p = float(last["rsi"]), float(d["rsi"].iloc[-4])
    mh, mh_p = float(last["macd_hist"]), float(prev["macd_hist"])
    mom_ok = (rsi > 50 and mh > 0) if up else (rsi < 50 and mh < 0)
    mom_part = (rsi > 50 or mh > 0) if up else (rsi < 50 or mh < 0)
    grow = (mh - mh_p) * sgn > 0
    ch.append(_c("Momentum (RSI + MACD)", PASS if mom_ok and grow else WARN if mom_part else FAIL,
                 f"RSI {rsi:.1f} ({'rising' if rsi > rsi_p else 'falling'}), MACD histogram {mh:+.2f} ({'strengthening' if grow else 'fading'} in the trade's favour)"))

    # 6. exhaustion
    exhausted = (rsi < 22) if not up else (rsi > 78)
    stretched = (rsi < 30) if not up else (rsi > 70)
    ch.append(_c("Exhaustion", FAIL if exhausted else WARN if stretched else PASS,
                 f"RSI {rsi:.1f}: " + ("extreme, a snap-back is likely; do not chase" if exhausted else "stretched, a pullback is possible" if stretched else "not stretched")))

    # 7. trend strength
    adx = float(last["adx"])
    ch.append(_c("Trend strength (ADX)", PASS if adx >= 22 else WARN if adx >= 15 else FAIL,
                 f"ADX {adx:.1f}: " + ("trending" if adx >= 22 else "weak trend" if adx >= 15 else "no trend, mostly chop: breakouts fail often")))

    # 8. not chasing: distance from EMA20 in ATRs, in the trade's direction
    ext = (px - e20) / atr * sgn
    ch.append(_c("Not chasing", FAIL if ext > 3.0 else WARN if ext > 2.0 else PASS,
                 f"price is {ext:+.1f} ATR from EMA20 in the trade's direction" + (" (late, the easy part of the move is gone)" if ext > 2.0 else "")))

    # 9. room to run: next opposing level
    sup, res = ind.pivots(d, k=3)
    day = d[d.index.date == d.index[-1].date()]
    dh, dl = float(day["high"].max()), float(day["low"].min())
    pd_levels: List[Tuple[str, float]] = []
    if daily is not None and len(daily) >= 2:
        pdy = daily.iloc[-2] if daily.index[-1].date() == d.index[-1].date() else daily.iloc[-1]
        pd_levels = [("prev-day high", float(pdy["high"])), ("prev-day low", float(pdy["low"])), ("prev-day close", float(pdy["close"]))]
    cands = ([("swing resistance", v) for v in res] + [("day high", dh)] + [(n, v) for n, v in pd_levels]) if up else \
            ([("swing support", v) for v in sup] + [("day low", dl)] + [(n, v) for n, v in pd_levels])
    ahead = sorted([(abs(v - px), n, v) for n, v in cands if (v - px) * sgn > 0.05 * atr])
    if ahead:
        dist, nm, lv = ahead[0]
        room = dist / atr
        ch.append(_c("Room to run", PASS if room >= ROOM_PASS else WARN if room >= ROOM_FAIL else FAIL,
                     f"next {'resistance' if up else 'support'} is {nm} {lv:.2f}, {room:.1f} ATR away" + ("" if room >= 1.5 else ": the trade runs into a wall almost at once")))
        target_lv = lv
    else:
        ch.append(_c("Room to run", PASS, "no level in the way: price is in open air in the trade's direction"))
        target_lv = px + sgn * 2 * atr

    # 10. candles
    pat = {k: bool(d[k].iloc[-2:].any()) for k in ("hammer", "shooting_star", "bull_engulf", "bear_engulf", "doji")}
    against = (pat["shooting_star"] or pat["bear_engulf"]) if up else (pat["hammer"] or pat["bull_engulf"])
    with_ = (pat["bull_engulf"] or pat["hammer"]) if up else (pat["bear_engulf"] or pat["shooting_star"])
    rng = max(float(last["high"] - last["low"]), 1e-9)
    close_pos = (float(last["close"] - last["low"]) / rng)
    strong = close_pos > 0.65 if up else close_pos < 0.35
    ch.append(_c("Candles", FAIL if against else PASS if (with_ or strong) else WARN,
                 ("a reversal candle against the trade formed in the last 2 bars" if against else "a confirming candle formed" if with_ else
                  f"last bar closed {close_pos * 100:.0f}% of the way up its range")))

    # 11. volume (indices carry none)
    rv = last.get("rvol")
    if rv is None or (isinstance(rv, float) and math.isnan(rv)) or float(d["volume"].tail(20).sum()) == 0:
        ch.append(_c("Volume", NA, "no volume on this series (index): not used"))
    else:
        rv = float(rv)
        ch.append(_c("Volume", PASS if rv >= 1.2 else WARN if rv >= 0.8 else FAIL, f"relative volume {rv:.2f}x the 20-bar average"))

    # 12. Bollinger
    bb = float(last["bb_up"]) - float(last["bb_lo"])
    pos = (px - float(last["bb_lo"])) / bb if bb > 0 else 0.5
    outside = (pos > 1.0) if up else (pos < 0.0)
    ch.append(_c("Bollinger", WARN if outside else PASS, f"price at {pos * 100:.0f}% of the 20-bar band" + (" (outside the band: stretched)" if outside else "")))

    # 13. higher timeframes: every one of 10m / 15m / 30m / 1h must be read; 15m is a hard requirement, 30m a heavy one, 1h and daily are context
    for mins, lab in ((10, "10m"), (15, "15m"), (30, "30m"), (60, "1h")):
        try:
            dx = ind.add_all(confirm.resample_complete(df5, mins)).dropna(subset=["ema20", "rsi"])
            lx = dx.iloc[-1]
            e9x, e20x, cx, rx = float(lx["ema9"]), float(lx["ema20"]), float(lx["close"]), float(lx["rsi"])
            ok = (cx > e20x and e9x > e20x) if up else (cx < e20x and e9x < e20x)
            half = (cx > e20x) if up else (cx < e20x)
            stx = int(lx["st_dir"]) == sgn
            why = f"{lab} close {cx:.2f} vs EMA20 {e20x:.2f}, EMA9 {'above' if e9x > e20x else 'below'} EMA20, RSI {rx:.0f}, Supertrend {'UP' if int(lx['st_dir']) == 1 else 'DOWN'}"
            if ok and stx:
                st_ = PASS
            elif ok or half:
                st_ = WARN if lab in ("1h", "30m") or half else FAIL
            else:
                st_ = WARN if lab == "1h" else FAIL                # the hourly chart disagreeing is a warning (counter-trend), the shorter ones are a veto
            ch.append(_c(f"{lab} confirmation", st_, why))
        except Exception:
            ch.append(_c(f"{lab} confirmation", WARN, f"{lab} chart unavailable (not enough bars)"))
    if daily is not None and len(daily) >= 25:
        dd = ind.add_all(daily.assign(volume=daily["volume"] if "volume" in daily else 0.0)).dropna(subset=["ema20"])
        ld = dd.iloc[-1]
        okd = (ld["close"] > ld["ema20"]) if up else (ld["close"] < ld["ema20"])
        ch.append(_c("Daily trend", PASS if okd else WARN, f"daily close {float(ld['close']):.2f} is {'above' if ld['close'] > ld['ema20'] else 'below'} the daily EMA20 {float(ld['ema20']):.2f}" +
                     ("" if okd else " (the trade is counter-trend on the daily chart: smaller edge)")))
    if len(sh) >= 2 and len(sl) >= 2:
        r = d["rsi"].tail(90).reset_index(drop=True)
        if not up and sl[-1][1] < sl[-2][1] and float(r.iloc[sl[-1][0]]) > float(r.iloc[sl[-2][0]]) + 3:
            ch.append(_c("Divergence", WARN, "bullish RSI divergence: price made a lower low but RSI did not (selling is weakening)"))
        elif up and sh[-1][1] > sh[-2][1] and float(r.iloc[sh[-1][0]]) < float(r.iloc[sh[-2][0]]) - 3:
            ch.append(_c("Divergence", WARN, "bearish RSI divergence: price made a higher high but RSI did not (buying is weakening)"))
        else:
            ch.append(_c("Divergence", PASS, "no RSI divergence against the trade"))

    # price-based plan (equity) or a derived invalidation / target (index)
    inval = (plan or {}).get("stop")
    if inval is None:
        inval = (max(e20, vw) + 0.25 * atr) if not up else (min(e20, vw) - 0.25 * atr)      # a close back through EMA20/VWAP invalidates it
    tgt = (plan or {}).get("target") or target_lv
    entry = (plan or {}).get("entry") or px
    risk, reward = abs(entry - inval), abs(tgt - entry)
    rr = reward / risk if risk > 0 else 0.0
    ch.append(_c("Reward : risk", PASS if rr >= RR_PASS else WARN if rr >= RR_FAIL else FAIL,
                 f"entry {entry:.2f}, invalidation {inval:.2f}, first target {tgt:.2f}: risk {risk:.2f} for reward {reward:.2f} = {rr:.2f}:1"))

    pts = {PASS: 1.0, WARN: 0.5, FAIL: 0.0}
    scored = [c for c in ch if c["status"] != NA]
    score = round(100 * sum(pts[c["status"]] for c in scored) / max(len(scored), 1), 1)
    crit_fail = [c["check"] for c in ch if c["check"] in CRITICAL and c["status"] == FAIL]
    n_fail = [c["check"] for c in ch if c["status"] == FAIL]
    soft = False
    if crit_fail == ["Reward : risk"] and n_fail == ["Reward : risk"] and score >= SOFT_RR_SCORE:
        verdict, soft = "GO", True                     # every other check passes or only warns; the weak reward:risk is accepted, tagged, and sized small
    elif crit_fail or len(n_fail) >= 3:
        verdict = "NO"
    elif score >= GO_SCORE and len(n_fail) <= 1:
        verdict = "GO"
    else:
        verdict = "WAIT"
    word = "BUY / bullish" if up else "SELL / bearish"
    head = (f"{verdict} {score:.0f}%: " + (f"blocked by {', '.join(crit_fail or n_fail)}" if verdict == "NO" else
            f"{len([c for c in ch if c['status'] == PASS])} of {len(scored)} checks agree" + (f"; watch {', '.join(n_fail + [c['check'] for c in ch if c['status'] == WARN][:2])}" if verdict == "GO" else
                                                                                           f"; not yet: {', '.join(n_fail + [c['check'] for c in ch if c['status'] == WARN][:3])}")))
    if soft:
        head = f"GO (LOWER-BAR ENTRY) {score:.0f}%: only Reward : risk fails ({rr:.2f}:1); every other check passes or warns"
    reading = (f"{label or 'Instrument'} {word}. Price {px:.2f} is {'above' if px > e20 else 'below'} EMA20 and {'above' if px > vw else 'below'} VWAP; "
               f"RSI {rsi:.0f}, ADX {adx:.0f}, ATR {atr:.2f}. Day range {dl:.2f}-{dh:.2f}. " + (f"Nearest levels: support {sup[:2]}, resistance {res[:2]}." if True else ""))
    levels = {"support": sup, "resistance": res, "day_high": dh, "day_low": dl, "vwap": round(vw, 2), "ema20": round(e20, 2),
              "entry": round(entry, 2), "invalidation": round(inval, 2), "target": round(tgt, 2), "atr": round(atr, 2)}
    return {"verdict": verdict, "soft": soft, "score": score, "headline": head, "reading": reading, "checks": ch, "levels": levels, "direction": direction,
            "price": round(px, 2), "bars_to": str(d.index[-1]), "frame": d}


# ---------------------------------------------------------------- drawing (pure SVG, no plotting dependency)
BG, PANEL, GRID, TXT, DIM = "#0b1220", "#111a2e", "#1f2a44", "#e2e8f0", "#7f8ba3"
UPC, DNC = "#22c55e", "#ef4444"


def chart_svg(rep: Dict[str, Any], title: str, n_bars: int = 78) -> str:
    d: pd.DataFrame = rep["frame"].tail(n_bars)
    lv = rep["levels"]
    W = 1180
    H = 830 + 16 * len(rep['checks'])
    L, R = 62, 150
    x0, x1 = L, W - R
    n = len(d)
    step = (x1 - x0) / n
    bw = max(2.0, step * 0.62)
    panes = {"price": (60, 470), "vol": (478, 528), "rsi": (546, 646), "macd": (664, 764)}
    o: List[str] = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="100%" font-family="ui-monospace,Menlo,monospace" font-size="11">',
                    f'<rect width="{W}" height="{H}" fill="{BG}"/>']

    def X(i: int) -> float:
        return x0 + step * (i + 0.5)

    def Y(v: float, lo: float, hi: float, p: Tuple[int, int]) -> float:
        return p[1] - (v - lo) / (hi - lo + 1e-12) * (p[1] - p[0])

    def text(x: float, y: float, s: str, fill: str = TXT, size: int = 11, anchor: str = "start", weight: str = "normal") -> str:
        return f'<text x="{x:.1f}" y="{y:.1f}" fill="{fill}" font-size="{size}" text-anchor="{anchor}" font-weight="{weight}">{html.escape(s)}</text>'

    o.append(text(L, 24, title, TXT, 15, weight="bold"))
    v = rep["verdict"]; vc = {"GO": UPC, "WAIT": "#f59e0b", "NO": DNC}[v]
    o.append(f'<rect x="{W - R - 250}" y="8" width="{250 + R - 12}" height="26" rx="5" fill="{vc}" opacity="0.18"/>')
    o.append(text(W - 18, 26, f"HAND REVIEW: {v} {rep['score']:.0f}%", vc, 14, "end", "bold"))
    p = panes["price"]
    prices = list(d["high"]) + list(d["low"]) + [lv["entry"], lv["invalidation"], lv["target"]] + list(lv["support"][:2]) + list(lv["resistance"][:2])
    lo, hi = min(prices), max(prices)
    pad = (hi - lo) * 0.05
    lo, hi = lo - pad, hi + pad
    for k in range(6):
        gy = p[0] + (p[1] - p[0]) * k / 5
        o.append(f'<line x1="{x0}" x2="{x1}" y1="{gy:.1f}" y2="{gy:.1f}" stroke="{GRID}" stroke-width="1"/>')
        o.append(text(x0 - 6, gy + 4, f"{hi - (hi - lo) * k / 5:.1f}", DIM, 10, "end"))
    # Bollinger band
    for col in ("bb_up", "bb_lo"):
        pts = " ".join(f"{X(i):.1f},{Y(float(v_), lo, hi, p):.1f}" for i, v_ in enumerate(d[col]) if not math.isnan(float(v_)))
        o.append(f'<polyline points="{pts}" fill="none" stroke="#475569" stroke-width="1" stroke-dasharray="3 3"/>')
    # candles
    for i, (ts, r) in enumerate(d.iterrows()):
        col = UPC if r["close"] >= r["open"] else DNC
        xc = X(i)
        o.append(f'<line x1="{xc:.1f}" x2="{xc:.1f}" y1="{Y(float(r["high"]), lo, hi, p):.1f}" y2="{Y(float(r["low"]), lo, hi, p):.1f}" stroke="{col}" stroke-width="1"/>')
        top, bot = Y(float(max(r["open"], r["close"])), lo, hi, p), Y(float(min(r["open"], r["close"])), lo, hi, p)
        o.append(f'<rect x="{xc - bw / 2:.1f}" y="{top:.1f}" width="{bw:.1f}" height="{max(bot - top, 1):.1f}" fill="{col}"/>')
    # overlays
    for col, name, stroke, w in (("ema9", "EMA9", "#38bdf8", 1.4), ("ema20", "EMA20", "#f59e0b", 1.6), ("ema50", "EMA50", "#94a3b8", 1.2), ("vwap", "VWAP", "#c084fc", 1.8)):
        pts = " ".join(f"{X(i):.1f},{Y(float(v_), lo, hi, p):.1f}" for i, v_ in enumerate(d[col]) if not math.isnan(float(v_)))
        o.append(f'<polyline points="{pts}" fill="none" stroke="{stroke}" stroke-width="{w}"/>')
    for i, (st, sd) in enumerate(zip(d["st_line"], d["st_dir"])):
        if not math.isnan(float(st)):
            o.append(f'<circle cx="{X(i):.1f}" cy="{Y(float(st), lo, hi, p):.1f}" r="1.6" fill="{UPC if sd == 1 else DNC}" opacity="0.8"/>')
    # swing markers
    sh, sl = _swings(d.reset_index(drop=True))
    for i, vv in sh:
        o.append(f'<path d="M{X(i) - 4:.1f},{Y(vv, lo, hi, p) - 9:.1f} L{X(i) + 4:.1f},{Y(vv, lo, hi, p) - 9:.1f} L{X(i):.1f},{Y(vv, lo, hi, p) - 3:.1f}Z" fill="{DNC}"/>')
    for i, vv in sl:
        o.append(f'<path d="M{X(i) - 4:.1f},{Y(vv, lo, hi, p) + 9:.1f} L{X(i) + 4:.1f},{Y(vv, lo, hi, p) + 9:.1f} L{X(i):.1f},{Y(vv, lo, hi, p) + 3:.1f}Z" fill="{UPC}"/>')

    used: List[float] = []

    def hline(val: float, color: str, label: str, dash: str = "6 4", bold: bool = False) -> None:
        if not (lo <= val <= hi):
            return
        yy = Y(val, lo, hi, p)
        ly = yy
        while any(abs(ly - u) < 12 for u in used):          # keep neighbouring labels readable
            ly += 12
        used.append(ly)
        o.append(f'<line x1="{x0}" x2="{x1}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="{color}" stroke-width="{1.8 if bold else 1}" stroke-dasharray="{dash}"/>')
        o.append(text(x1 + 6, ly + 4, f"{label} {val:.2f}", color, 10, weight="bold" if bold else "normal"))
    hline(lv["entry"], "#38bdf8", "ENTRY", "", True)
    hline(lv["invalidation"], DNC, "STOP/INVALID", "8 3", True)
    hline(lv["target"], UPC, "TARGET", "8 3", True)
    for s_ in lv["support"][:2]:
        hline(s_, "#4ade80", "S")
    for r_ in lv["resistance"][:2]:
        hline(r_, "#f87171", "R")
    hline(lv["day_high"], "#64748b", "day high", "2 3")
    hline(lv["day_low"], "#64748b", "day low", "2 3")
    # arrow at the last candle in the trade direction
    ax, ay = X(n - 1), Y(float(d["close"].iloc[-1]), lo, hi, p)
    ar = rep["direction"] == "UP"
    o.append(f'<path d="M{ax:.1f},{ay + (22 if ar else -22):.1f} L{ax:.1f},{ay + (6 if ar else -6):.1f}" stroke="#fde047" stroke-width="2.5"/>')
    o.append(f'<path d="M{ax - 6:.1f},{ay + (12 if ar else -12):.1f} L{ax:.1f},{ay + (4 if ar else -4):.1f} L{ax + 6:.1f},{ay + (12 if ar else -12):.1f}" fill="none" stroke="#fde047" stroke-width="2.5"/>')
    # legend
    lg = [("EMA9", "#38bdf8"), ("EMA20", "#f59e0b"), ("EMA50", "#94a3b8"), ("VWAP", "#c084fc"), ("Bollinger", "#475569"), ("Supertrend", UPC)]
    for k, (nm, cl) in enumerate(lg):
        o.append(f'<rect x="{x0 + 8 + k * 96}" y="{p[0] + 4}" width="12" height="3" fill="{cl}"/>' + text(x0 + 24 + k * 96, p[0] + 10, nm, DIM, 10))
    # volume
    pv = panes["vol"]; vmax = max(float(d["volume"].max()), 1.0)
    o.append(text(x0 + 4, pv[0] + 10, "Volume" if float(d["volume"].sum()) > 0 else "Volume (none on an index)", DIM, 10))
    for i, (ts, r) in enumerate(d.iterrows()):
        hh = float(r["volume"]) / vmax * (pv[1] - pv[0]) if vmax > 1 else 0
        o.append(f'<rect x="{X(i) - bw / 2:.1f}" y="{pv[1] - hh:.1f}" width="{bw:.1f}" height="{hh:.1f}" fill="{UPC if r["close"] >= r["open"] else DNC}" opacity="0.55"/>')
    # RSI
    pr = panes["rsi"]
    o.append(f'<rect x="{x0}" y="{pr[0]}" width="{x1 - x0}" height="{pr[1] - pr[0]}" fill="{PANEL}"/>')
    for lvl, col in ((70, "#f87171"), (50, GRID), (30, "#4ade80")):
        yy = Y(lvl, 0, 100, pr)
        o.append(f'<line x1="{x0}" x2="{x1}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="{col}" stroke-dasharray="3 3" stroke-width="1"/>' + text(x0 - 6, yy + 4, str(lvl), DIM, 10, "end"))
    pts = " ".join(f"{X(i):.1f},{Y(float(v_), 0, 100, pr):.1f}" for i, v_ in enumerate(d["rsi"]) if not math.isnan(float(v_)))
    o.append(f'<polyline points="{pts}" fill="none" stroke="#38bdf8" stroke-width="1.6"/>')
    o.append(text(x0 + 4, pr[0] + 12, f"RSI(14) = {float(d['rsi'].iloc[-1]):.1f}", TXT, 11, weight="bold"))
    # MACD
    pm = panes["macd"]
    o.append(f'<rect x="{x0}" y="{pm[0]}" width="{x1 - x0}" height="{pm[1] - pm[0]}" fill="{PANEL}"/>')
    ml = max(float(d["macd_hist"].abs().max()), float(d["macd"].abs().max()), 1e-6)
    zero = Y(0, -ml, ml, pm)
    o.append(f'<line x1="{x0}" x2="{x1}" y1="{zero:.1f}" y2="{zero:.1f}" stroke="{GRID}"/>')
    for i, v_ in enumerate(d["macd_hist"]):
        yy = Y(float(v_), -ml, ml, pm)
        o.append(f'<rect x="{X(i) - bw / 2:.1f}" y="{min(yy, zero):.1f}" width="{bw:.1f}" height="{abs(yy - zero):.1f}" fill="{UPC if v_ >= 0 else DNC}" opacity="0.7"/>')
    for col, stroke in (("macd", "#38bdf8"), ("macd_sig", "#f59e0b")):
        pts = " ".join(f"{X(i):.1f},{Y(float(v_), -ml, ml, pm):.1f}" for i, v_ in enumerate(d[col]) if not math.isnan(float(v_)))
        o.append(f'<polyline points="{pts}" fill="none" stroke="{stroke}" stroke-width="1.3"/>')
    o.append(text(x0 + 4, pm[0] + 12, f"MACD hist = {float(d['macd_hist'].iloc[-1]):+.2f}   ADX = {float(d['adx'].iloc[-1]):.1f}", TXT, 11, weight="bold"))
    # time axis
    for i in range(0, n, max(n // 8, 1)):
        o.append(text(X(i), panes["macd"][1] + 16, d.index[i].astimezone(IST).strftime("%H:%M"), DIM, 10, "middle"))
    # checklist under the charts
    y = 800
    o.append(text(L, y, "What each indicator says", TXT, 12, weight="bold"))
    for k, c in enumerate(rep["checks"]):
        cl = {PASS: UPC, WARN: "#f59e0b", FAIL: DNC, NA: DIM}[c["status"]]
        o.append(text(L, y + 20 + k * 16, f"{c['status']:<4} {c['check']}: {c['why']}"[:185], cl, 10.5))
    o.append(text(L, H - 8, rep["headline"][:185], TXT, 11, weight="bold"))
    o.append("</svg>")
    return "\n".join(o)


# ---------------------------------------------------------------- run + store
def run(name: str, direction: str, df5: pd.DataFrame, daily: Optional[pd.DataFrame] = None, plan: Optional[Dict[str, float]] = None,
        label: str = "", now: Optional[datetime] = None, traded_as: str = "") -> Dict[str, Any]:
    """Review, draw, save. Returns the summary (without the dataframe) including the review id."""
    now = (now or datetime.now(IST)).astimezone(IST)
    rep = analyse(df5, direction, daily, plan, label or name)
    rid = f"{now.strftime('%H%M%S')}-{name}-{direction}".replace(" ", "")
    folder = STORE / now.strftime("%Y-%m-%d")
    folder.mkdir(parents=True, exist_ok=True)
    title = f"{label or name} · {'BUY / CALL side' if direction == 'UP' else 'SELL / PUT side'} · 5m · reviewed {now.strftime('%d %b %H:%M IST')}"
    (folder / f"{rid}.svg").write_text(chart_svg(rep, title), encoding="utf-8")
    out = {k: v for k, v in rep.items() if k != "frame"}
    out.update({"id": f"{now.strftime('%Y-%m-%d')}/{rid}", "name": name, "label": label or name, "at": now.isoformat(), "traded_as": traded_as})
    (folder / f"{rid}.json").write_text(json.dumps(out, default=str), encoding="utf-8")
    return out


def list_reviews(limit: int = 60, day: Optional[str] = None) -> List[Dict[str, Any]]:
    files = sorted(STORE.glob(f"{day or '*'}/*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    out = []
    for f in files:
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
            out.append({k: j.get(k) for k in ("id", "name", "label", "direction", "verdict", "score", "headline", "at", "price", "traded_as")})
        except Exception:
            continue
    return out


def get_review(rid: str) -> Optional[Dict[str, Any]]:
    p = (STORE / f"{rid}.json").resolve()
    if STORE.resolve() not in p.parents or not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def chart_path(rid: str) -> Optional[Path]:
    p = (STORE / f"{rid}.svg").resolve()
    return p if STORE.resolve() in p.parents and p.exists() else None

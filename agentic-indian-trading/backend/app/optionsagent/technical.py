"""Phase C-2: TECHNICAL agent. Multi-timeframe (daily trend, 15m structure, 5m trigger) -> a view, or NO_TRADE.

NO_TRADE is the default and a normal output. A direction needs ALL of: sufficient fresh COMPLETED bars, daily trend, 15m structure and a 5m
trigger agreeing. Indices carry no volume, so volume is only used when present. Nothing here sizes or places anything.
Output is evidence for the structure selector - these rules have NOT been shown to have an edge (that is Phase G's job)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import List, Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from ..strategies import indicators as ind

IST = ZoneInfo("Asia/Kolkata")
MIN_DAILY, MIN_15M, MIN_5M = 60, 40, 30


@dataclass
class TechView:
    direction: str = "NO_TRADE"          # UP | DOWN | RANGE | NO_TRADE
    strength: int = 0                    # 0..100
    invalidation: Optional[float] = None  # underlying price that voids the view
    expected_move: Optional[float] = None  # ATR-based points from now to the close of the session (1 sigma-ish, not a target)
    atr_5m: float = 0.0
    atr_15m: float = 0.0
    atr_daily: float = 0.0
    spot: float = 0.0
    support: List[float] = field(default_factory=list)
    resistance: List[float] = field(default_factory=list)
    trigger: str = ""
    reasons: List[str] = field(default_factory=list)
    no_trade_reason: str = ""


def _no(reason: str, **kw) -> TechView:
    return TechView(no_trade_reason=reason, reasons=[reason], **kw)


def _fresh(df: pd.DataFrame, minutes: int, now: datetime, slack: int = 3) -> bool:
    last = df.index[-1].to_pydatetime()
    return (now - last).total_seconds() <= (minutes * (1 + slack)) * 60


def _complete(df: pd.DataFrame, minutes: int, now: datetime) -> pd.DataFrame:
    """Drop the bar still forming (a bar stamped t is complete at t+minutes)."""
    if len(df) and df.index[-1].to_pydatetime() + timedelta(minutes=minutes) > now:
        return df.iloc[:-1]
    return df


def analyze(daily: pd.DataFrame, m15: pd.DataFrame, m5: pd.DataFrame, now: datetime, session_close_min: int = 15 * 60 + 15) -> TechView:
    for name, df, n in (("daily", daily, MIN_DAILY), ("15m", m15, MIN_15M), ("5m", m5, MIN_5M)):
        if df is None or len(df) < n:
            return _no(f"insufficient {name} data ({0 if df is None else len(df)} < {n} bars)")
    m15, m5 = _complete(m15, 15, now), _complete(m5, 5, now)
    if len(m15) < MIN_15M or len(m5) < MIN_5M:
        return _no("insufficient completed intraday bars")
    if not (_fresh(m5, 5, now) and _fresh(m15, 15, now)):
        return _no("intraday data is stale")

    spot = float(m5["close"].iloc[-1])
    atr_d = float(ind.atr(daily, 14).iloc[-1]); atr15 = float(ind.atr(m15, 14).iloc[-1]); atr5 = float(ind.atr(m5, 14).iloc[-1])
    if not np.isfinite([atr_d, atr15, atr5]).all() or min(atr_d, atr15, atr5) <= 0:
        return _no("ATR not computable")
    mins_left = max(session_close_min - (now.astimezone(IST).hour * 60 + now.astimezone(IST).minute), 0)
    base = dict(spot=spot, atr_5m=atr5, atr_15m=atr15, atr_daily=atr_d, expected_move=round(atr_d * np.sqrt(mins_left / 375), 2))

    # daily trend
    dc = daily["close"]; e20, e50 = ind.ema(dc, 20), ind.ema(dc, 50)
    adx_d = float(ind.adx(daily, 14).iloc[-1])
    slope = float(e20.iloc[-1] / e20.iloc[-6] - 1) * 100
    d_up = dc.iloc[-1] > e20.iloc[-1] > e50.iloc[-1] and slope > 0.15
    d_dn = dc.iloc[-1] < e20.iloc[-1] < e50.iloc[-1] and slope < -0.15
    # 15m structure
    c15 = m15["close"]; v15 = ind.session_vwap(m15)
    e9_15, e20_15 = ind.ema(c15, 9), ind.ema(c15, 20)
    s_up = c15.iloc[-1] > v15.iloc[-1] and e9_15.iloc[-1] > e20_15.iloc[-1]
    s_dn = c15.iloc[-1] < v15.iloc[-1] and e9_15.iloc[-1] < e20_15.iloc[-1]
    sup, res = ind.pivots(m15, k=2)
    base.update(support=sup, resistance=res)
    adx15 = float(ind.adx(m15, 14).iloc[-1])

    # 5m trigger: close beyond the prior 12-bar range (breakout) or reclaim of EMA20 in a trend (pullback)
    c5 = m5["close"]; e20_5 = ind.ema(c5, 20)
    rng_hi, rng_lo = float(m5["high"].iloc[-13:-1].max()), float(m5["low"].iloc[-13:-1].min())
    body_ok = abs(float(c5.iloc[-1]) - float(m5["open"].iloc[-1])) >= 0.3 * atr5
    vol = m5["volume"].iloc[-1] if "volume" in m5 else 0
    vol_ok = True if not (m5["volume"].iloc[-20:] > 0).any() else bool(ind.relative_volume(m5).iloc[-1] >= 1.2)
    t_up = ("breakout" if c5.iloc[-1] > rng_hi and body_ok and vol_ok else
            "pullback" if c5.iloc[-2] < e20_5.iloc[-2] and c5.iloc[-1] > e20_5.iloc[-1] and body_ok else "")
    t_dn = ("breakdown" if c5.iloc[-1] < rng_lo and body_ok and vol_ok else
            "pullback" if c5.iloc[-2] > e20_5.iloc[-2] and c5.iloc[-1] < e20_5.iloc[-1] and body_ok else "")

    if d_up and s_up and t_up:
        low15 = float(m15["low"].iloc[-6:].min())
        inv = round(min(low15, spot - 1.0 * atr15), 2)
        st = int(min(100, 40 + 1.2 * min(adx_d, 30) + (15 if t_up == "breakout" else 5) + (10 if adx15 >= 20 else 0)))
        return TechView("UP", st, inv, trigger=t_up, reasons=[f"daily uptrend (20>50 EMA, slope {slope:+.2f}%)", "15m above VWAP, EMA9>EMA20", f"5m {t_up}"], **base)
    if d_dn and s_dn and t_dn:
        hi15 = float(m15["high"].iloc[-6:].max())
        inv = round(max(hi15, spot + 1.0 * atr15), 2)
        st = int(min(100, 40 + 1.2 * min(adx_d, 30) + (15 if t_dn == "breakdown" else 5) + (10 if adx15 >= 20 else 0)))
        return TechView("DOWN", st, inv, trigger=t_dn, reasons=[f"daily downtrend (20<50 EMA, slope {slope:+.2f}%)", "15m below VWAP, EMA9<EMA20", f"5m {t_dn}"], **base)

    # RANGE: weak trend on both horizons and price inside the recent range -> a view for premium-selling structures, not a trade by itself
    if adx_d < 18 and adx15 < 18 and abs(slope) < 0.15 and rng_lo <= spot <= rng_hi:
        return TechView("RANGE", int(max(0, 60 - 2 * adx15)), None, reasons=[f"ADX daily {adx_d:.0f} / 15m {adx15:.0f} low, price inside range"], **base)
    why = []
    if not (d_up or d_dn): why.append("no clean daily trend")
    elif not (s_up if d_up else s_dn): why.append("15m structure disagrees with daily")
    else: why.append("no 5m trigger")
    return _no("; ".join(why), **base)

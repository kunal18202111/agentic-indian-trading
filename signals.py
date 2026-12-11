"""Rule-based signal engine. The LLM never decides trades; these rules do."""
import math

import numpy as np
import pandas as pd

from config import (ATR_SL_MULT, BUY_SCORE, AVOID_SCORE, CAPITAL,
                    MAX_POSITION_PCT, RISK_PER_TRADE_PCT)


def score_frame(d: pd.DataFrame) -> pd.Series:
    """Technical score per bar. Range about -7 .. +7."""
    s = pd.Series(0.0, index=d.index)

    # Trend
    s += np.where((d.close > d.ema50) & (d.ema50 > d.ema200), 2,
         np.where((d.close < d.ema50) & (d.ema50 < d.ema200), -2,
         np.where(d.close > d.ema50, 1, -1)))
    s += np.where(d.ema20 > d.ema50, 1, -1)

    # Momentum
    s += np.where(d.rsi < 30, 1,
         np.where(d.rsi > 75, -1,
         np.where((d.rsi >= 50) & (d.rsi <= 68), 1, 0)))
    up = d.macd_hist > d.macd_hist.shift()
    s += np.where((d.macd_hist > 0) & up, 1,
         np.where((d.macd_hist < 0) & ~up, -1, 0))

    # Volume spike confirms direction
    spike = d.volume > 1.5 * d.volume.rolling(20).mean()
    s += np.where(spike & (d.close > d.close.shift()), 1,
         np.where(spike & (d.close < d.close.shift()), -1, 0))

    # Breakout above previous 20-day high
    s += np.where(d.close > d.high.rolling(20).max().shift(), 1, 0)
    return s


def trade_plan(entry: float, atr_val: float, capital=CAPITAL):
    """Entry, stop-loss, targets and position size (long-only)."""
    sl = entry - ATR_SL_MULT * atr_val
    risk = entry - sl
    if risk <= 0:
        return None
    t1, t2 = entry + 2 * risk, entry + 3 * risk
    qty_risk = math.floor(capital * RISK_PER_TRADE_PCT / 100 / risk)
    qty_cap = math.floor(capital * MAX_POSITION_PCT / 100 / entry)
    qty = max(0, min(qty_risk, qty_cap))
    return {
        "entry": round(entry, 2), "sl": round(sl, 2),
        "t1": round(t1, 2), "t2": round(t2, 2),
        "qty": qty, "risk_inr": round(qty * risk, 2),
    }


def decide(total_score: float) -> str:
    if total_score >= BUY_SCORE:
        return "BUY"
    if total_score <= AVOID_SCORE:
        return "AVOID/EXIT"
    return "WAIT"


def analyze(d: pd.DataFrame, news_score: float = 0.0, capital=CAPITAL):
    """d must already have indicators. Uses the last completed bar."""
    tech = float(score_frame(d).iloc[-1])
    total = tech + news_score
    last = d.iloc[-1]
    action = decide(total)
    plan = trade_plan(float(last.close), float(last.atr), capital)
    return {
        "action": action, "tech": tech, "news": news_score, "total": total,
        "close": round(float(last.close), 2), "rsi": round(float(last.rsi), 1),
        "trend": "UP" if last.close > last.ema50 > last.ema200 else
                 "DOWN" if last.close < last.ema50 < last.ema200 else "MIXED",
        "plan": plan if action == "BUY" else None,
    }

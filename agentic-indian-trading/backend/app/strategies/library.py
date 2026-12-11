"""The three launch strategies. Each has explicit entry, stop, target, time window and regime filter.
The first three are long-only; breakdown_short is the paper-only short seller. 5-minute bars; the bar index is the bar start time."""
from __future__ import annotations

from datetime import time
from typing import Dict, Optional

import pandas as pd

from ..config import TradingConfig
from ..trading.types import MarketContext, RawSignal
from .base import Strategy


class OpeningRangeBreakout(Strategy):
    """Opening range = first 3 bars (09:15-09:30). Enter the FIRST 5-min close above the range high.
    Entry: close > OR high, volume >= 1.3x average, close > VWAP, ADX >= 18, only until 11:30.
    Stop: OR low (capped at 1.5% of price). Target: 2R. Exit also at square-off or trend failure."""
    name = "orb"
    min_bars = 20

    def window(self, cfg):
        return cfg.t("first_entry_after"), min(cfg.t("no_new_entries_after"), time(11, 30))

    def evaluate(self, symbol, df, ctx, cfg) -> Optional[RawSignal]:
        bar = self._ready(df, ctx, cfg)
        if bar is None:
            return None
        day = df.index[-1].date()
        today = df[df.index.date == day]
        opening = today[today.index.time < time(9, 30)]
        if len(opening) < 3:
            return None
        or_hi, or_lo = float(opening["high"].max()), float(opening["low"].min())
        after = today[today.index.time >= time(9, 30)]
        # first close above OR high only (not a re-entry on a later bar)
        crossed = after[after["close"] > or_hi]
        if crossed.empty or crossed.index[0] != df.index[-1]:
            return None
        if not (bar["rvol"] >= 1.3 and bar["close"] > bar["vwap"] and bar["adx"] >= 18):
            return None
        return self._build(symbol, df, or_lo, [
            f"first close above opening-range high {or_hi:.2f}", f"rvol {bar['rvol']:.1f}",
            f"above VWAP, ADX {bar['adx']:.0f}", f"stop at OR low {or_lo:.2f}"])


class VWAPMomentum(Strategy):
    """Trend continuation above VWAP. Entry: close above VWAP and a rising VWAP, EMA9 > EMA20, RSI 55-72,
    ADX >= 20, rvol >= 1.3, and a fresh 12-bar high (momentum burst). Window 09:45-14:00.
    Stop: lower of VWAP and entry - 1.5 ATR. Target 2R."""
    name = "vwap_momentum"

    def window(self, cfg):
        return max(cfg.t("first_entry_after"), time(9, 45)), min(cfg.t("no_new_entries_after"), time(14, 0))

    def evaluate(self, symbol, df, ctx, cfg) -> Optional[RawSignal]:
        bar = self._ready(df, ctx, cfg)
        if bar is None or pd.isna(bar["hh12"]) or pd.isna(bar["rvol"]):
            return None
        ok = (bar["close"] > bar["vwap"] and bar["vwap_slope"] > 0 and bar["ema9"] > bar["ema20"]
              and 55 <= bar["rsi"] <= 72 and bar["adx"] >= 20 and bar["rvol"] >= 1.3
              and bar["close"] > bar["hh12"])
        if not ok:
            return None
        stop = min(float(bar["vwap"]), float(bar["close"]) - 1.5 * float(bar["atr"]))
        return self._build(symbol, df, stop, [
            "close above rising VWAP", "EMA9>EMA20", f"RSI {bar['rsi']:.0f}, ADX {bar['adx']:.0f}",
            f"rvol {bar['rvol']:.1f}", "new 12-bar high"])


class EMATrendPullback(Strategy):
    """Buy a pullback to the EMA20 inside an established up-trend.
    Trend: EMA20 > EMA50, close > EMA50, ADX >= 18, supertrend up. Pullback: low touched within 0.25% of EMA20 in
    the last 3 bars. Trigger: current bar closes green above EMA9 and EMA20, RSI 45-65. Window 09:45-14:15.
    Stop: lowest low of last 3 bars minus 0.1 ATR. Target 2R."""
    name = "ema_pullback"

    def window(self, cfg):
        return max(cfg.t("first_entry_after"), time(9, 45)), min(cfg.t("no_new_entries_after"), time(14, 15))

    def evaluate(self, symbol, df, ctx, cfg) -> Optional[RawSignal]:
        bar = self._ready(df, ctx, cfg)
        if bar is None:
            return None
        last3 = df.iloc[-3:]
        touched = ((last3["low"] <= last3["ema20"] * 1.0025) & (last3["low"] >= last3["ema20"] * 0.99)).any()
        ok = (bar["ema20"] > bar["ema50"] and bar["close"] > bar["ema50"] and bar["adx"] >= 18
              and bar["st_dir"] == 1 and touched and bar["close"] > bar["open"]
              and bar["close"] > bar["ema9"] and bar["close"] > bar["ema20"] and 45 <= bar["rsi"] <= 65)
        if not ok:
            return None
        stop = float(last3["low"].min()) - 0.1 * float(bar["atr"])
        return self._build(symbol, df, stop, [
            "up-trend: EMA20>EMA50, supertrend up", f"pullback to EMA20 ({bar['ema20']:.2f})",
            "green close above EMA9/EMA20", f"RSI {bar['rsi']:.0f}"])


class BreakdownShort(Strategy):
    """Mirror image of a breakout: SHORT a stock whose 5m close breaks the prior 30-minute low while it is below VWAP and
    EMA50, EMA9<EMA20, volume is up (rvol>=1.2), ADX>=18 and RSI is 22-45 (not already washed out).
    Stop: the prior 30-minute high or 1.5 ATR above entry, whichever is closer. Target: 2R+. PAPER ONLY."""
    name = "breakdown_short"
    min_bars = 60

    def evaluate(self, symbol, df, ctx, cfg) -> Optional[RawSignal]:
        bar = self._ready(df, ctx, cfg, short=True)
        if bar is None or len(df) < 8:
            return None
        prior = df.iloc[-7:-1]
        if not (float(bar["close"]) < float(prior["low"].min())):
            return None
        c = float(bar["close"])
        if not (c < bar["vwap"] and c < bar["ema50"] and bar["ema9"] < bar["ema20"] and bar["rvol"] >= 1.2
                and bar["adx"] >= 18 and 22 <= bar["rsi"] <= 45):
            return None
        stop = min(float(prior["high"].max()), c + 1.5 * float(bar["atr"]))
        return self._build_short(symbol, df, stop, [
            f"closed below the prior 30-min low {float(prior['low'].min()):.2f}", "below VWAP and EMA50, EMA9<EMA20",
            f"rvol {bar['rvol']:.1f}, ADX {bar['adx']:.0f}, RSI {bar['rsi']:.0f}"], rr=2.0)


def default_strategies() -> Dict[str, Strategy]:
    return {s.name: s for s in (OpeningRangeBreakout(), VWAPMomentum(), EMATrendPullback(), BreakdownShort())}

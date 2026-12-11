from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import time
from typing import List, Optional

import pandas as pd

from ..config import TradingConfig
from ..trading.types import MarketContext, RawSignal

MAX_STOP_PCT = 1.5          # reject setups whose stop is wider than this % of price
MIN_RR = 2.0                # minimum target multiple of risk (set from config each cycle)
MIN_STOP_PCT = 0.0          # if >0, widen stops tighter than this % of price (round-trip costs swamp tiny stops); 0 = off


class Strategy(ABC):
    """A strategy sees only COMPLETED 5-minute bars (df already has indicators) and returns a long signal or None.
    Deterministic: no randomness, no LLM."""
    name: str = "base"
    min_bars: int = 60

    def window(self, cfg: TradingConfig) -> tuple[time, time]:
        return cfg.t("first_entry_after"), cfg.t("no_new_entries_after")

    def _ready(self, df: pd.DataFrame, ctx: MarketContext, cfg: TradingConfig, short: bool = False) -> Optional[pd.Series]:
        """Common gates: enough data, session window, market regime. Returns the last bar if OK."""
        if len(df) < self.min_bars:
            return None
        bar = df.iloc[-1]
        if bar[["atr", "vwap", "ema20", "ema50", "rsi", "adx"]].isna().any():
            return None
        start, end = self.window(cfg)
        # bar index is the bar START; the bar is complete at +5min, so a bar starting at 14:25 closes 14:30
        t = df.index[-1].time()
        if not (start <= t < end):
            return None
        if ctx.regime == ("BULLISH" if short else "BEARISH"):     # no longs in a bearish market, no shorts in a bullish one
            return None
        return bar

    def _build(self, symbol: str, df: pd.DataFrame, stop: float, reasons: List[str], rr: float = 2.0) -> Optional[RawSignal]:
        bar = df.iloc[-1]
        entry = float(bar["close"])
        rr = max(rr, MIN_RR)
        if MIN_STOP_PCT > 0 and entry - stop > 0:
            stop = min(stop, entry * (1 - MIN_STOP_PCT / 100))
        risk = entry - stop
        if risk <= 0 or risk / entry * 100 > MAX_STOP_PCT:
            return None
        return RawSignal(symbol=symbol, strategy=self.name, entry=round(entry, 2), stop=round(stop, 2),
                         target=round(entry + rr * risk, 2), bar_ts=str(df.index[-1]), reasons=reasons,
                         atr=float(bar["atr"]))

    def _build_short(self, symbol: str, df: pd.DataFrame, stop: float, reasons: List[str], rr: float = 2.0) -> Optional[RawSignal]:
        bar = df.iloc[-1]
        entry = float(bar["close"])
        rr = max(rr, MIN_RR)
        if MIN_STOP_PCT > 0 and stop - entry > 0:
            stop = max(stop, entry * (1 + MIN_STOP_PCT / 100))
        risk = stop - entry
        if risk <= 0 or risk / entry * 100 > MAX_STOP_PCT:
            return None
        return RawSignal(symbol=symbol, strategy=self.name, entry=round(entry, 2), stop=round(stop, 2),
                         target=round(entry - rr * risk, 2), bar_ts=str(df.index[-1]), reasons=reasons,
                         atr=float(bar["atr"]), side="SHORT")

    @abstractmethod
    def evaluate(self, symbol: str, df: pd.DataFrame, ctx: MarketContext, cfg: TradingConfig) -> Optional[RawSignal]: ...

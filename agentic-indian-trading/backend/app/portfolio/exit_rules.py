"""Exit logic shared by the live portfolio manager AND the backtester (so they cannot drift apart)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

import pandas as pd

from ..config import TradingConfig
from ..trading.types import Position


@dataclass
class ExitDecision:
    exit: bool = False
    reason: str = ""
    new_stop: Optional[float] = None


def evaluate_exit(pos: Position, price: float, now: datetime, cfg: TradingConfig,
                  bar: Optional[pd.Series] = None) -> ExitDecision:
    """`price` is the latest price (1-minute monitoring). `bar` is the last COMPLETED 5m bar with indicators,
    given only when a new bar has just closed (enables momentum / volatility checks)."""
    if pos.short:
        return _evaluate_short(pos, price, now, cfg, bar)
    pos.high_water = max(pos.high_water or pos.entry, price)
    if now.timetz().replace(tzinfo=None) >= cfg.t("square_off_time"):
        return ExitDecision(True, "square-off")
    if price <= pos.stop:
        return ExitDecision(True, "stop-loss" if pos.stop < pos.entry else "trailing-stop")
    if price >= pos.target:
        return ExitDecision(True, "target")

    if cfg.target_stop_only:
        return ExitDecision(False)
    new_stop = pos.stop
    r = pos.r
    if r > 0:
        if pos.high_water >= pos.entry + 1.0 * r:
            new_stop = max(new_stop, pos.entry)                        # breakeven after +1R
        if pos.high_water >= pos.entry + 1.5 * r and bar is not None and bar.get("atr"):
            new_stop = max(new_stop, pos.high_water - 1.0 * float(bar["atr"]))   # trail by 1 ATR after +1.5R
    if bar is not None:
        atr = float(bar.get("atr") or 0)
        if atr and (bar["high"] - bar["low"]) > 3 * atr and bar["close"] < bar["open"]:
            return ExitDecision(True, "abnormal-volatility")
        if cfg.momentum_reversal_exit and bar["close"] < bar["vwap"] and bar["ema9"] < bar["ema20"] and price < pos.entry + 0.5 * r:
            return ExitDecision(True, "momentum-reversal")
    return ExitDecision(False, "", new_stop if new_stop > pos.stop else None)


def _evaluate_short(pos: Position, price: float, now: datetime, cfg: TradingConfig, bar: Optional[pd.Series]) -> ExitDecision:
    """Mirror image of the long rules. `high_water` holds the lowest price seen since entry."""
    pos.high_water = min(pos.high_water or pos.entry, price)
    if now.timetz().replace(tzinfo=None) >= cfg.t("square_off_time"):
        return ExitDecision(True, "square-off")
    if price >= pos.stop:
        return ExitDecision(True, "stop-loss" if pos.stop > pos.entry else "trailing-stop")
    if price <= pos.target:
        return ExitDecision(True, "target")
    if cfg.target_stop_only:
        return ExitDecision(False)
    new_stop = pos.stop
    r = pos.r
    if r > 0:
        if pos.high_water <= pos.entry - 1.0 * r:
            new_stop = min(new_stop, pos.entry)                          # breakeven after +1R
        if pos.high_water <= pos.entry - 1.5 * r and bar is not None and bar.get("atr"):
            new_stop = min(new_stop, pos.high_water + 1.0 * float(bar["atr"]))
    if bar is not None:
        atr = float(bar.get("atr") or 0)
        if atr and (bar["high"] - bar["low"]) > 3 * atr and bar["close"] > bar["open"]:
            return ExitDecision(True, "abnormal-volatility")
    return ExitDecision(False, "", new_stop if new_stop < pos.stop else None)

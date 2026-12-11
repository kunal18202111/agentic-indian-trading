from __future__ import annotations

from typing import Dict

import pandas as pd

from ..market_data.providers import MarketData
from ..market_data.sectors import SECTOR_INDEX
from ..strategies import indicators as ind
from ..trading.types import MarketContext
from .base import Agent


def index_view(df: pd.DataFrame) -> dict:
    d = df.copy()
    d["vwap"] = ind.session_vwap(d)
    d["ema9"], d["ema20"] = ind.ema(d["close"], 9), ind.ema(d["close"], 20)
    day = d[d.index.date == d.index[-1].date()]
    last = d.iloc[-1]
    chg = (float(last["close"]) / float(day["open"].iloc[0]) - 1) * 100 if len(day) else 0.0
    return {"close": float(last["close"]), "vwap": float(last["vwap"]), "ema9": float(last["ema9"]),
            "ema20": float(last["ema20"]), "change_pct": chg}


class MarketIntelligenceAgent(Agent):
    name = "market_intelligence"

    def __init__(self, db, md: MarketData):
        super().__init__(db)
        self.md = md

    def assess(self, breadth: float = 0.5) -> MarketContext:
        def go() -> MarketContext:
            ctx = MarketContext(breadth=breadth)
            n50 = index_view(self.md.index_candles("NIFTY 50", "5m", 5))
            ctx.index_change_pct = n50["change_pct"]
            up = n50["close"] > n50["vwap"] and n50["ema9"] > n50["ema20"]
            down = n50["close"] < n50["vwap"] and n50["ema9"] < n50["ema20"]
            if up and n50["change_pct"] > 0.1 and breadth >= 0.45:
                ctx.regime = "BULLISH"
            elif down and n50["change_pct"] < -0.1 and breadth <= 0.55:
                ctx.regime = "BEARISH"
            else:
                ctx.regime = "SIDEWAYS"
            ctx.data_ok = True
            notes = [f"NIFTY {n50['change_pct']:+.2f}% today, {'above' if n50['close'] > n50['vwap'] else 'below'} VWAP",
                     f"breadth {breadth:.0%} advancing"]
            for extra in ("BANK NIFTY",):
                try:
                    v = index_view(self.md.index_candles(extra, "5m", 5)); notes.append(f"{extra} {v['change_pct']:+.2f}%")
                except Exception:
                    notes.append(f"{extra}: data unavailable")
            try:
                vix = float(self.md.index_candles("INDIA VIX", "5m", 5)["close"].iloc[-1])
                ctx.volatility = "HIGH" if vix >= 20 else "LOW" if vix <= 12 else "NORMAL"
                notes.append(f"India VIX {vix:.1f}")
                if ctx.volatility == "HIGH" and ctx.regime == "BULLISH":
                    ctx.regime = "SIDEWAYS"           # do not trust a bullish read when volatility is extreme
            except Exception:
                notes.append("India VIX: data unavailable")
            for sec, idx in SECTOR_INDEX.items():
                try:
                    c = index_view(self.md.index_candles(idx, "5m", 5))["change_pct"]
                    (ctx.strong_sectors if c > 0.3 else ctx.weak_sectors if c < -0.3 else []).append(sec)
                except Exception:
                    continue
            ctx.notes = notes
            return ctx
        return self.run_safely("assess market regime", go, default=MarketContext(notes=["market data unavailable"]),
                               summarize=lambda c: f"{c.regime} vol={c.volatility} " + "; ".join(c.notes[:2]))

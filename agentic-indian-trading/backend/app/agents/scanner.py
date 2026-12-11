from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

import pandas as pd

from ..config import TradingConfig
from ..market_data.providers import MarketData
from ..market_data.sectors import sector_of
from ..strategies import indicators as ind
from ..trading.types import MarketContext
from .base import Agent


@dataclass
class Candidate:
    symbol: str
    df: pd.DataFrame                       # 5m bars WITH indicators
    sector: str
    avg_turnover_cr: float
    rel_strength: float
    rvol: float
    atr_pct: float
    score: float
    reasons: List[str] = field(default_factory=list)


class ScannerAgent(Agent):
    name = "stock_scanner"

    def __init__(self, db, md: MarketData):
        super().__init__(db)
        self.md = md
        self.rejected: Dict[str, str] = {}
        self.universe: List[dict] = []          # every scanned symbol with change%, for gainers/losers/breadth

    def turnover_cr(self, symbol: str) -> float:
        d = self.md.candles(symbol, "1d", 30)
        return float((d["close"] * d["volume"]).tail(20).mean() / 1e7)

    def scan(self, symbols: List[str], cfg: TradingConfig, ctx: MarketContext, top_n: int = 10,
             index_change: float = 0.0, short_n: int = 0) -> tuple[List[Candidate], float]:
        """Returns (ranked candidates, breadth of the universe)."""
        def go():
            out, up, seen = [], 0, 0
            self.rejected = {}
            self.universe = []
            for s in symbols:
                if s in cfg.blocked_symbols:
                    self.rejected[s] = "blocked"; continue
                try:
                    raw = self.md.candles(s, "5m", 5)
                    if len(raw) < 60:
                        self.rejected[s] = "insufficient data"; continue
                    d = ind.add_all(raw)
                    last = d.iloc[-1]
                    today = d[d.index.date == d.index[-1].date()]
                    chg = (float(last["close"]) / float(today["open"].iloc[0]) - 1) * 100
                    seen += 1; up += chg > 0
                    self.universe.append({"symbol": s, "price": round(float(last["close"]), 2), "change_pct": round(chg, 2),
                                          "rvol": None if pd.isna(last["rvol"]) else round(float(last["rvol"]), 2)})
                    px = float(last["close"])
                    if not (cfg.min_price <= px <= cfg.max_price):
                        self.rejected[s] = "price range"; continue
                    to = self.turnover_cr(s)
                    if to < cfg.min_avg_turnover_cr:
                        self.rejected[s] = f"illiquid ({to:.0f} cr)"; continue
                    atr_pct = float(last["atr"]) / px * 100
                    if not (0.12 <= atr_pct <= 1.2):
                        self.rejected[s] = f"volatility {atr_pct:.2f}% outside band"; continue
                    rvol = float(last["rvol"]) if pd.notna(last["rvol"]) else 0.0
                    rs = chg - index_change
                    sector = sector_of(s)
                    score = rs * 1.0 + min(rvol, 3) * 1.5 + (1.0 if sector in ctx.strong_sectors else -1.0 if sector in ctx.weak_sectors else 0)
                    out.append(Candidate(s, d, sector, to, rs, rvol, atr_pct, score,
                                         [f"rel.strength {rs:+.2f}%", f"rvol {rvol:.1f}", f"turnover {to:.0f} cr"]))
                except Exception as e:
                    self.rejected[s] = f"error: {e}"
            out.sort(key=lambda c: -c.score)
            picked = out[:top_n]
            if short_n:                                           # the weakest names are the short candidates
                picked += [c for c in out[::-1][:short_n] if c not in picked]
            return picked, (up / seen if seen else 0.5)
        return self.run_safely("scan universe", go, default=([], 0.5),
                               summarize=lambda r: f"{len(r[0])} candidates, breadth {r[1]:.0%}, rejected {len(self.rejected)}")

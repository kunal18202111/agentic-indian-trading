from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Any, Dict, List, Optional


@dataclass
class Quote:
    symbol: str
    ltp: float
    ts: datetime
    bid: Optional[float] = None
    ask: Optional[float] = None
    volume: Optional[int] = None
    source: str = "unknown"          # e.g. "zerodha", "angel-live", "replay"

    @property
    def spread_pct(self) -> Optional[float]:
        if self.bid and self.ask and self.ltp:
            return (self.ask - self.bid) / self.ltp * 100
        return None


@dataclass
class MarketContext:
    regime: str = "UNKNOWN"          # BULLISH / BEARISH / SIDEWAYS / UNKNOWN
    index_change_pct: float = 0.0
    breadth: float = 0.5             # fraction of watchlist advancing
    volatility: str = "NORMAL"       # LOW / NORMAL / HIGH
    strong_sectors: List[str] = field(default_factory=list)
    weak_sectors: List[str] = field(default_factory=list)
    data_ok: bool = False
    notes: List[str] = field(default_factory=list)


@dataclass
class RawSignal:
    symbol: str
    strategy: str
    entry: float
    stop: float
    target: float
    bar_ts: str
    reasons: List[str]
    atr: float = 0.0
    side: str = "LONG"               # LONG or SHORT (shorts are PAPER-only)

    @property
    def risk_per_share(self) -> float:
        return abs(self.entry - self.stop)

    @property
    def reward_per_share(self) -> float:
        return abs(self.target - self.entry)

    @property
    def rr(self) -> float:
        return self.reward_per_share / self.risk_per_share if self.risk_per_share > 0 else 0.0


@dataclass
class TradeProposal:
    signal: RawSignal
    sector: str = "OTHER"
    avg_turnover_cr: float = 0.0
    quote: Optional[Quote] = None
    score: float = 0.0
    news_risk: str = "NONE"          # NONE / LOW / HIGH
    upper_circuit: Optional[float] = None
    lower_circuit: Optional[float] = None


@dataclass
class Position:
    symbol: str
    strategy: str
    qty: int
    entry: float
    stop: float
    target: float
    entry_ts: datetime
    initial_stop: float
    sector: str = "OTHER"
    entry_reason: str = ""
    stop_order_id: Optional[str] = None
    last_price: float = 0.0
    high_water: float = 0.0          # best price seen: the high for a long, the low for a short
    entry_charges: float = 0.0
    side: str = "LONG"

    @property
    def short(self) -> bool:
        return self.side == "SHORT"

    @property
    def r(self) -> float:
        return abs(self.entry - self.initial_stop)

    def unrealised(self) -> float:
        if not self.last_price:
            return 0.0
        return ((self.entry - self.last_price) if self.short else (self.last_price - self.entry)) * self.qty

    def market_value(self) -> float:
        """Cash-equivalent value: a short ties up its entry notional and gains when the price falls."""
        px = self.last_price or self.entry
        return self.qty * ((2 * self.entry - px) if self.short else px)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["entry_ts"] = self.entry_ts.isoformat()
        d["unrealised"] = round(self.unrealised(), 2)
        return d


@dataclass
class RiskDecision:
    approved: bool
    qty: int = 0
    reasons: List[str] = field(default_factory=list)      # why rejected, or notes when approved
    halt: bool = False                                     # a loss limit tripped: stop all new trading

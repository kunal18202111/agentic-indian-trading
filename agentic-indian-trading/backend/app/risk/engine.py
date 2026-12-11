"""Deterministic risk engine. No LLM, no network, no randomness. Its veto is final:
nothing in the system can place an entry order without an approved RiskDecision from here."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Dict, List
from zoneinfo import ZoneInfo

from ..config import TradingConfig
from ..trading import costs
from ..trading.types import Position, RiskDecision, TradeProposal

IST = ZoneInfo("Asia/Kolkata")
CIRCUIT_MARGIN_PCT = 1.0     # reject when price is this close to an exchange price band edge


@dataclass
class PortfolioState:
    cash: float
    positions: List[Position] = field(default_factory=list)
    realized_today: float = 0.0
    realized_week: float = 0.0
    peak_equity: float = 0.0
    open_order_symbols: set = field(default_factory=set)
    order_times: List[datetime] = field(default_factory=list)
    broker_funds: float | None = None          # live margin available; None in research/paper
    day_halted: bool = False                   # a loss limit already tripped today
    uncertain_orders: int = 0                  # orders whose broker status is unknown
    qty_cap: int | None = None                 # go-live stage cap. LIVE with None means 1 share (fail closed); never raised by code on its own

    def invested(self) -> float:
        return sum(p.qty * p.entry for p in self.positions)

    def unrealised(self) -> float:
        return sum(p.unrealised() for p in self.positions)

    def equity(self) -> float:
        return self.cash + sum(p.market_value() for p in self.positions)


class RiskEngine:
    def decide(self, p: TradeProposal, st: PortfolioState, cfg: TradingConfig, now: datetime,
               kill_engaged: bool = False, live: bool = False) -> RiskDecision:
        sig = p.signal
        why: List[str] = []
        halt = False
        now = now.astimezone(IST)

        # ---- hard stops first ----
        if kill_engaged:
            return RiskDecision(False, 0, ["kill switch engaged"], halt=True)
        if st.uncertain_orders:
            return RiskDecision(False, 0, ["unreconciled order(s): trading paused until broker state is verified"], halt=True)
        if st.day_halted:
            return RiskDecision(False, 0, ["daily trading halt already active"], halt=True)

        # ---- loss limits (use configured capital as the base) ----
        cap = cfg.capital
        day_pnl = st.realized_today + st.unrealised()
        if day_pnl <= -cap * cfg.daily_loss_pct / 100:
            why.append(f"daily loss limit hit ({day_pnl:.0f})"); halt = True
        if st.realized_week + st.unrealised() <= -cap * cfg.weekly_loss_pct / 100:
            why.append("weekly loss limit hit"); halt = True
        peak = max(st.peak_equity, cap)
        if (peak - st.equity()) / peak * 100 >= cfg.max_drawdown_pct:
            why.append("maximum drawdown reached"); halt = True

        # ---- session ----
        if now.weekday() >= 5 or now.date().isoformat() in cfg.holidays:
            why.append("market closed (weekend/holiday)")
        t = now.time()
        if not (cfg.t("first_entry_after") <= t < cfg.t("no_new_entries_after")):
            why.append("outside the allowed entry window")

        # ---- data quality ----
        q = p.quote
        if q is None:
            why.append("no live quote")
        else:
            age = (now - q.ts.astimezone(IST)).total_seconds()
            limit = cfg.quote_stale_secs if live else max(cfg.quote_stale_secs, cfg.paper_quote_stale_secs)
            if age > limit:
                why.append(f"stale quote ({age:.0f}s old, limit {limit:.0f}s)")
            if q.spread_pct is not None and q.spread_pct > cfg.max_spread_pct:
                why.append(f"spread {q.spread_pct:.2f}% too wide")
            if abs(q.ltp - sig.entry) / sig.entry * 100 > 0.5:
                why.append("price moved >0.5% from signal price")
        if live and (p.upper_circuit is None or p.lower_circuit is None):
            why.append("circuit limits unknown (required in live mode)")

        # ---- instrument filters ----
        if sig.symbol in cfg.blocked_symbols:
            why.append("symbol blocked (surveillance/manual)")
        if p.avg_turnover_cr < cfg.min_avg_turnover_cr:
            why.append(f"illiquid: avg turnover {p.avg_turnover_cr:.1f} cr")
        if not (cfg.min_price <= sig.entry <= cfg.max_price):
            why.append("price outside allowed range")
        if p.upper_circuit and sig.entry >= p.upper_circuit * (1 - CIRCUIT_MARGIN_PCT / 100):
            why.append("too close to upper circuit")
        if p.lower_circuit and sig.entry <= p.lower_circuit * (1 + CIRCUIT_MARGIN_PCT / 100):
            why.append("too close to lower circuit")
        if p.news_risk == "HIGH":
            why.append("high-risk news on this stock")

        # ---- portfolio rules ----
        if any(x.symbol == sig.symbol for x in st.positions) or sig.symbol in st.open_order_symbols:
            why.append("duplicate: position or order already open (no averaging down)")
        if len(st.positions) >= cfg.max_positions:
            why.append("max concurrent positions reached")
        now_ts = now.timestamp()
        recent = [x for x in st.order_times if now_ts - x.timestamp() < 60]
        if len(recent) >= cfg.max_orders_per_min:
            why.append("order-rate limit")
        sector_val = sum(x.qty * x.entry for x in st.positions if x.sector == p.sector)

        # ---- stop / reward validity ----
        short = sig.side == "SHORT"
        if sig.stop <= 0 or (sig.stop <= sig.entry if short else sig.stop >= sig.entry):
            why.append("invalid or missing stop-loss")
        if (sig.target >= sig.entry) if short else (sig.target <= sig.entry):
            why.append("invalid target")
        if short and live:
            why.append("short selling is paper-only")

        # ---- sizing ----
        qty = 0
        if sig.stop and ((sig.stop > sig.entry) if short else (sig.stop < sig.entry)):
            risk_per_share = abs(sig.entry - sig.stop)
            risk_amount = cap * cfg.risk_per_trade_pct / 100
            qty = math.floor(risk_amount / risk_per_share)
            deploy_room = cap * cfg.max_deployment_pct / 100 - st.invested()
            qty = min(qty, math.floor(max(deploy_room, 0) / sig.entry))
            funds = st.cash if st.broker_funds is None else min(st.cash, st.broker_funds)
            qty = min(qty, math.floor(max(funds, 0) / sig.entry))            # no leverage
            sector_room = cap * cfg.max_sector_exposure_pct / 100 - sector_val
            qty = min(qty, math.floor(max(sector_room, 0) / sig.entry))
            if live:
                qty = min(qty, 1 if st.qty_cap is None else st.qty_cap)           # Step 7: staged live size
            if qty < 1:
                why.append("quantity is zero after risk / deployment / funds / sector limits")
            else:
                # reward:risk AFTER costs and slippage
                slip = sig.entry * cfg.slippage_pct / 100
                cost_ps = (costs.round_trip_short if short else costs.round_trip)(qty, sig.entry, sig.target) / qty
                net_reward = abs(sig.target - sig.entry) - cost_ps - 2 * slip
                net_risk = risk_per_share + cost_ps + 2 * slip
                if net_reward / net_risk < cfg.min_risk_reward:
                    why.append(f"reward:risk after costs {net_reward / net_risk:.2f} < {cfg.min_risk_reward}")

        if why:
            return RiskDecision(False, 0, why, halt=halt)
        return RiskDecision(True, qty, [f"approved qty {qty}"])

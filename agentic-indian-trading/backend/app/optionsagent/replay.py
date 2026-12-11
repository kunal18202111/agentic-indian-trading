"""Replay harness: the real Pipeline/Executor/RiskGate run against recorded (or synthetic) chain snapshots.

ReplayBroker fills ONLY against quotes: BUY at the ask, SELL at the bid of the snapshot `latency` snapshots AFTER the order (so a fast move
costs you), never at the mid and never at a price that was not quoted. `stress` widens the half-spread (1.5 = the validation stress).
Exchange-side OCO is modelled as a stop-LIMIT: if the market gaps below the limit the stop does NOT fill - like the real thing.
Limits of the harness (stated in every report): research/news gates are not replayable without point-in-time news; fills are at the touch
with no queue/size impact; one-snapshot latency is a guess, not a measurement.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import count
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from ..brokers.base import BrokerOrder, BrokerPosition, OrderRejected, OrderRequest
from ..brokers.groww.fno import Chain, InstrumentMaster
from .executor import ExecCfg, OptionExecutor
from .pipeline import Pipeline
from .research import ResearchVerdict
from .riskgate import RiskGate, RiskLimits
from .structure import OptCfg

Quotes = Dict[str, Tuple[float, float]]            # symbol -> (bid, ask)


@dataclass
class Snap:
    ts: datetime
    chains: Dict[str, Dict[str, Chain]]            # underlying -> expiry -> Chain
    quotes: Quotes
    spot: Dict[str, float]


def make_snap(ts: datetime, chains: Dict[str, Dict[str, Chain]]) -> Snap:
    q: Quotes = {}
    for u, by in chains.items():
        for ch in by.values():
            for c in ch.contracts:
                if c.symbol and c.bid > 0 and c.ask > 0:
                    q[c.symbol] = (c.bid, c.ask)
    return Snap(ts, chains, q, {u: next(iter(by.values())).spot for u, by in chains.items()})


class ReplayBroker:
    name = "replay"
    is_live = False

    def __init__(self, snaps: List[Snap], capital: float, latency: int = 1, stress: float = 1.0):
        self.snaps, self.cash0, self.latency, self.stress = snaps, capital, latency, stress
        self.i = 0
        self.orders_: Dict[str, BrokerOrder] = {}
        self.pos: Dict[str, int] = {}
        self.cash = capital
        self.prot: Dict[str, Dict[str, Any]] = {}
        self._ids = count(1)

    # ---- quotes ----
    def _q(self, sym: str, idx: int) -> Optional[Tuple[float, float]]:
        idx = min(idx, len(self.snaps) - 1)
        q = self.snaps[idx].quotes.get(sym)
        if q is None:
            return None
        bid, ask = q
        mid, half = (bid + ask) / 2, (ask - bid) / 2 * self.stress
        return max(mid - half, 0.05), mid + half

    # ---- orders ----
    def funds(self) -> float: return self.cash

    def place_order(self, req: OrderRequest) -> str:
        oid = f"R{next(self._ids)}"
        o = BrokerOrder(oid, req.symbol, req.side, req.qty, "OPEN", tag=req.tag, price=req.price)
        self.orders_[oid] = o
        q = self._q(req.symbol, self.i + self.latency)
        if q is not None:
            bid, ask = q
            if req.side == "BUY" and req.price >= ask:
                self._fill(o, ask)
            elif req.side == "SELL" and req.price <= bid:
                self._fill(o, bid)
        return oid

    def _fill(self, o: BrokerOrder, px: float) -> None:
        o.filled_qty, o.avg_price, o.status = o.qty, px, "COMPLETE"
        d = o.qty if o.side == "BUY" else -o.qty
        self.pos[o.symbol] = self.pos.get(o.symbol, 0) + d
        self.cash -= d * px                                 # fees are charged by the executor's own cost model, not here

    def get_order(self, oid): return self.orders_[oid]
    def cancel_order(self, oid):
        o = self.orders_[oid]
        if not o.terminal: o.status = "CANCELLED"
    def orders(self): return list(self.orders_.values())
    def find_by_tag(self, tag): return next((o for o in self.orders_.values() if o.tag == tag), None)
    def positions(self): return [BrokerPosition(s, q, 0.0) for s, q in self.pos.items() if q]

    # ---- OCO as stop-LIMIT + limit target ----
    def place_protection(self, symbol, side, qty, stop, target=None, tag=""):
        pid = f"oco_{next(self._ids)}"
        self.prot[pid] = dict(symbol=symbol, qty=qty, stop=stop, limit=round(stop * 0.995, 2), target=target, status="TRIGGER PENDING", px=0.0, filled=0)
        return pid
    def modify_protection(self, pid, stop=None, target=None, side="SELL"):
        p = self.prot[pid]
        if stop is not None: p["stop"], p["limit"] = stop, round(stop * 0.995, 2)
        if target is not None: p["target"] = target
        return pid
    def cancel_protection(self, pid):
        if self.prot[pid]["status"] == "TRIGGER PENDING": self.prot[pid]["status"] = "CANCELLED"
    def get_protection(self, pid):
        p = self.prot[pid]
        return BrokerOrder(pid, p["symbol"], "SELL", p["qty"], p["status"], filled_qty=p["filled"], avg_price=p["px"])

    def advance(self, i: int) -> None:
        self.i = i
        for pid, p in self.prot.items():
            if p["status"] != "TRIGGER PENDING":
                continue
            q = self._q(p["symbol"], i)
            if q is None:
                continue
            bid, _ = q
            if p["target"] is not None and bid >= p["target"]:
                fill = p["target"]
            elif bid <= p["stop"] and bid >= p["limit"]:
                fill = bid                                    # triggered and the limit is marketable
            else:
                continue                                      # not triggered, or gapped below the stop-limit: no fill
            p.update(status="COMPLETE", px=fill, filled=p["qty"])
            self.pos[p["symbol"]] = self.pos.get(p["symbol"], 0) - p["qty"]
            self.cash += p["qty"] * fill


@dataclass
class BtCfg:
    capital: float = 1_500_000.0
    decide_every_min: int = 5
    latency: int = 0                  # 0 = fill against the same snapshot the decision used (no look-ahead); 1 = one snapshot later (sensitivity)
    stress: float = 1.0
    cost_k: float = 1.0
    underlyings: Tuple[str, ...] = ("NIFTY",)
    limits_overrides: Dict[str, Any] = field(default_factory=dict)


@dataclass
class BtResult:
    trades: List[Dict[str, Any]]
    r: List[float]
    pnl: float
    cycles: Dict[str, int]
    days: int
    notes: List[str]
    cash_delta: float = 0.0
    unwind_pnl: float = 0.0
    unwind_gross: float = 0.0


def run_backtest(snaps: List[Snap], master: InstrumentMaster, bars_fn, iv_hist_fn, cfg: BtCfg, opt: Optional[OptCfg] = None,
                 research_fn: Optional[Callable] = None) -> BtResult:
    opt = opt or OptCfg(capital=cfg.capital)
    opt = OptCfg(**{**opt.__dict__, "capital": cfg.capital, "costs": opt.costs.scaled(cfg.cost_k)})
    broker = ReplayBroker(snaps, cfg.capital, cfg.latency, cfg.stress)
    clk = count(0, 1.0)
    ex = OptionExecutor(broker, ExecCfg(costs=opt.costs), notify=lambda *a: None, sleep=lambda s: None, clock=lambda: next(clk) * 0.01,
                        kill_fn=lambda: False)
    gate = RiskGate(RiskLimits(capital=cfg.capital, min_rr_after_costs=opt.min_rr_after_costs, **cfg.limits_overrides))
    cur = {"snap": None}

    def equity() -> float:
        unreal = 0.0
        for p in ex.positions.values():
            v = ex.value(p, {s: {"bid": b, "ask": a} for s, (b, a) in cur["snap"].quotes.items()}) if cur["snap"] else None
            if v is not None:
                unreal += ((-p.entry_net - v) if p.is_credit else (v - p.entry_net)) * p.units
        return cfg.capital + sum(c["pnl"] for c in ex.closed) + unreal

    pipe = Pipeline(ex, gate, opt, master, research_fn=research_fn or (lambda u, n: ResearchVerdict(underlying=u, blocked=False)),
                    bars_fn=bars_fn, iv_history_fn=iv_hist_fn, equity_fn=equity, cash_fn=lambda: broker.cash,
                    margin_fn=lambda plan, lots: {"ok": True, "required": max(plan.entry_net, 0) * plan.lot * lots},
                    price_band_fn=lambda plan: (0.05, 1e9))
    cycles: Dict[str, int] = {}
    days = set()
    for i, sn in enumerate(snaps):
        cur["snap"] = sn
        broker.advance(i)
        days.add(sn.ts.date())
        qd = {s: {"bid": b, "ask": a} for s, (b, a) in sn.quotes.items()}
        if ex.positions:
            atr = {}
            if sn.ts.minute % 5 == 0:                          # ATR only changes on a new 5m bar; compute it then
                for p in ex.positions.values():
                    try:
                        _, m15, _ = bars_fn(p.underlying, sn.ts)
                        from ..strategies import indicators as _ind
                        atr[p.underlying] = float(_ind.atr(m15, 14).iloc[-1])
                    except Exception:
                        pass
            ex.tick(sn.ts, qd, sn.spot, atr=atr or None, new_5m_bar=(sn.ts.minute % 5 == 0))
        gate.update_equity(sn.ts, equity())
        if sn.ts.minute % cfg.decide_every_min == 0 and not ex.halted:
            for u in cfg.underlyings:
                if u in sn.chains:
                    res = pipe.cycle(sn.ts, u, sn.chains[u], sn.ts, sn.ts)
                    k = f"{res.stage}"
                    cycles[k] = cycles.get(k, 0) + 1
        last_of_day = i + 1 == len(snaps) or snaps[i + 1].ts.date() != sn.ts.date()
        if last_of_day and ex.positions:
            for p in list(ex.positions.values()):
                ex.close(p, "end-of-data", sn.ts, qd)
    trades = [c for c in ex.closed if c.get("structure") != "UNWIND"] + []
    unwinds = [c for c in ex.closed if c.get("structure") == "UNWIND"]
    r = [t["r"] for t in trades if t.get("r") is not None]
    notes = ["research/news gate not replayed (no point-in-time news history)", f"latency={cfg.latency} snapshot(s), stress={cfg.stress}, cost_k={cfg.cost_k}"]
    if unwinds:
        notes.append(f"{len(unwinds)} unwind round-trips booked (pnl {sum(u['pnl'] for u in unwinds):.0f})")
    return BtResult(trades, r, float(sum(c["pnl"] for c in ex.closed)), cycles, len(days), notes, broker.cash - cfg.capital, float(sum(u["pnl"] for u in unwinds)), float(sum(u["gross"] for u in unwinds)))

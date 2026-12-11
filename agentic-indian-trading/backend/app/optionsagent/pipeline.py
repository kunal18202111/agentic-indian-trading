"""One decision cycle for one underlying: research -> technical -> IV rank -> structure -> sizing -> risk gate -> (confirmation) -> executor.
The SAME class runs in the backtest (ReplayBroker), the paper forward-test and live: only the broker and the data feeds differ."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

import pandas as pd

from ..brokers.groww.fno import Chain, InstrumentMaster
from . import technical
from .executor import OptionExecutor, OptPosition
from .research import ResearchVerdict
from .riskgate import GateDecision, RiskGate, Snapshot
from .structure import OptCfg, Plan, iv_rank, select, size


@dataclass
class CycleResult:
    underlying: str
    stage: str                         # research | technical | structure | sizing | gate | confirm | entered | entry_failed
    reasons: List[str] = field(default_factory=list)
    plan: Optional[Plan] = None
    position: Optional[OptPosition] = None


class Pipeline:
    def __init__(self, executor: OptionExecutor, gate: RiskGate, cfg: OptCfg, master: InstrumentMaster, *,
                 research_fn: Callable[[str, datetime], ResearchVerdict],
                 bars_fn: Callable[[str, datetime], Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]],
                 iv_history_fn: Callable[[str], List[float]],
                 equity_fn: Callable[[], float], cash_fn: Callable[[], float],
                 margin_fn: Callable[[Plan, int], Dict[str, Any]],
                 live: bool = False, kill_fn: Callable[[], bool] = lambda: False,
                 confirm_fn: Optional[Callable[[str, Plan], bool]] = None,
                 extra_snapshot: Optional[Callable[[str, Chain], Dict[str, Any]]] = None,
                 price_band_fn: Optional[Callable[[Plan], Tuple[float, float]]] = None):
        self.ex, self.gate, self.cfg, self.master = executor, gate, cfg, master
        self.research_fn, self.bars_fn, self.iv_history_fn = research_fn, bars_fn, iv_history_fn
        self.equity_fn, self.cash_fn, self.margin_fn = equity_fn, cash_fn, margin_fn
        self.live, self.kill_fn, self.confirm_fn, self.extra = live, kill_fn, confirm_fn, extra_snapshot
        self.price_band_fn = price_band_fn

    @staticmethod
    def atm_iv(ch: Chain) -> Optional[float]:
        cs = [c for c in ch.contracts if c.iv > 0]
        if not cs:
            return None
        k = min(cs, key=lambda c: abs(c.strike - ch.spot)).strike
        v = [c.iv for c in cs if c.strike == k]
        return sum(v) / len(v)

    def cycle(self, now: datetime, underlying: str, chains: Dict[str, Chain], quote_ts: datetime, spot_ts: datetime) -> CycleResult:
        verdict = self.research_fn(underlying, now)
        if verdict.blocked:
            return CycleResult(underlying, "research", verdict.reasons)
        daily, m15, m5 = self.bars_fn(underlying, now)
        view = technical.analyze(daily, m15, m5, now)
        if view.direction == "NO_TRADE":
            return CycleResult(underlying, "technical", [view.no_trade_reason])
        first = chains[sorted(chains)[0]]
        ivr = iv_rank(self.atm_iv(first) or 0.0, self.iv_history_fn(underlying))
        d = select(view, verdict, chains, now, self.cfg, ivr, self.master)
        if d.plan is None:
            return CycleResult(underlying, "structure", d.rejections)
        ins = self.master.get(d.plan.legs[0].symbol)
        if ins is None:
            return CycleResult(underlying, "sizing", [f"{d.plan.legs[0].symbol} is not in the instrument master: refusing"], d.plan)
        d = size(d.plan, self.cfg, self.cash_fn(), self.margin_fn, ins.max_order_qty)
        if d.plan is None:
            return CycleResult(underlying, "sizing", d.rejections)
        plan = d.plan
        snap = Snapshot(now=now, live=self.live, equity=self.equity_fn(), quote_ts=quote_ts, spot_ts=spot_ts,
                        open_positions=[{"underlying": p.underlying, "max_loss": p.entry_net * p.units if not p.is_credit else p.r0 * p.units}
                                        for p in self.ex.positions.values()],
                        todays_closed=self.ex.todays_closed(now.date()), kill_engaged=self.kill_fn(), executor_halted=self.ex.halted,
                        uncertain_orders=0, freeze_qty=ins.max_order_qty if ins else None, price_band=self.price_band_fn(plan) if self.price_band_fn else None,       # unknown stays None -> LIVE rejects
                        
                        underlying_move_pct=None, circuit_band_pct=None, is_expiry_day=(plan.dte <= 0), data_ok=True,
                        **(self.extra(underlying, first) if self.extra else {}))
        g = self.gate.decide(plan, snap)
        if not g.approved:
            return CycleResult(underlying, "gate", g.reasons, plan)
        if g.needs_confirmation and not (self.confirm_fn and self.confirm_fn(g.token, plan) and self.gate.confirm(g.token, plan, "owner", now)):
            return CycleResult(underlying, "confirm", ["awaiting/denied human confirmation"], plan)
        pos = self.ex.enter(plan, now)
        return CycleResult(underlying, "entered" if pos else "entry_failed", [] if pos else ["order set not completed"], plan, pos)

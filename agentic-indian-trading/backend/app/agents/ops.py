from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional

import pandas as pd

from ..portfolio.manager import PortfolioManager
from ..risk.engine import RiskDecision
from ..trading.execution import ExecutionService
from ..trading.types import Quote, TradeProposal
from .base import Agent


class ExecutionAgent(Agent):
    """Sends ONLY risk-approved proposals. It has no way to override a rejection and no access to mode changes."""
    name = "trade_execution"

    def __init__(self, db, exec_: ExecutionService, pm: PortfolioManager):
        super().__init__(db)
        self.exec, self.pm = exec_, pm

    def execute(self, reviewed: List[tuple], state, now: datetime) -> List[dict]:
        def go():
            out = []
            for d, prop, rd in reviewed:
                if not rd.approved:
                    out.append({"symbol": d["symbol"], "status": "REJECTED_BY_RISK", "reasons": rd.reasons}); continue
                r = self.exec.enter(prop, rd, state)
                if r.filled_qty > 0:
                    self.pm.open_position(prop, r.filled_qty, r.avg_price, now)
                out.append({"symbol": d["symbol"], "status": r.status, "filled": r.filled_qty,
                            "avg_price": r.avg_price, "message": r.message})
            return out
        return self.run_safely("execute approved trades", go, default=[],
                               summarize=lambda o: ", ".join(f"{x['symbol']}:{x['status']}" for x in o))


class PortfolioAgent(Agent):
    name = "portfolio_management"

    def __init__(self, db, pm: PortfolioManager):
        super().__init__(db)
        self.pm = pm

    def monitor(self, quotes: Dict[str, Quote], now: datetime, bars: Optional[Dict[str, pd.Series]] = None) -> List[str]:
        return self.run_safely("monitor positions", lambda: self.pm.monitor(quotes, now, bars), default=[],
                               summarize=lambda e: f"{len(self.pm.positions)} open; {len(e)} events")

    def reconcile(self) -> Optional[str]:
        return self.run_safely("reconcile with broker", self.pm.reconcile, default="reconcile failed",
                               summarize=lambda r: r or "in sync")

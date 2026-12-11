"""Paper forward-test accounting and the go-live checklist. Nothing here enables anything: it only REPORTS whether each gate is met.

Forward test = the same Pipeline on live data against a paper broker for >= 8 weeks and >= 50 trades. For every entry/exit we keep the
price the MODEL assumed (quote at decision time) and the price the paper/real fill got, so slippage is measured, not assumed.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from ..validation.stats import expectancy_ci


@dataclass
class FillRecord:
    day: date
    symbol: str
    side: str
    qty: int
    model_px: float          # touch price the backtest model would have used
    fill_px: float           # what the (paper or live) broker actually gave

    @property
    def slip_per_unit(self) -> float:        # positive = worse than the model
        return (self.fill_px - self.model_px) if self.side == "BUY" else (self.model_px - self.fill_px)


def slippage_report(fills: List[FillRecord]) -> Dict[str, float]:
    if not fills:
        return {"n": 0, "mean_slip": 0.0, "mean_slip_pct": 0.0, "total_rs": 0.0}
    tot = sum(f.slip_per_unit * f.qty for f in fills)
    pct = sum(f.slip_per_unit / f.model_px * 100 for f in fills if f.model_px > 0) / len(fills)
    return {"n": len(fills), "mean_slip": sum(f.slip_per_unit for f in fills) / len(fills), "mean_slip_pct": pct, "total_rs": tot}


@dataclass
class GoLive:
    checks: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    @property
    def ready_for_one_lot_live(self) -> bool:
        return all(v["ok"] for v in self.checks.values())


def go_live_report(validation_gate_passed: bool, forward_r: List[float], forward_first: Optional[date], forward_last: Optional[date],
                   fills: List[FillRecord], model_slip_pct: float, halts_unresolved: int, reconcile_mismatches_last_30d: int,
                   min_days: int = 56, min_trades: int = 50, slip_tolerance: float = 1.25) -> GoLive:
    """Gates for moving from paper to ONE live lot. Scaling beyond one lot is a separate manual decision this function never makes."""
    days = (forward_last - forward_first).days if forward_first and forward_last else 0
    e = expectancy_ci(forward_r)
    slip = slippage_report(fills)
    c = {
        "backtest_validation_gate": {"ok": validation_gate_passed},
        "forward_days>=56": {"ok": days >= min_days, "value": days, "need": min_days},
        "forward_trades>=50": {"ok": e.n >= min_trades, "value": e.n, "need": min_trades},
        "forward_expectancy_ci_low>0": {"ok": e.lo > 0, "value": round(e.lo, 4), "mean": round(e.mean_r, 4)},
        "slippage_within_model": {"ok": slip["n"] > 0 and slip["mean_slip_pct"] <= model_slip_pct * slip_tolerance, "value": round(slip["mean_slip_pct"], 3),
                                  "model": model_slip_pct, "tolerance": slip_tolerance},
        "no_unresolved_halts": {"ok": halts_unresolved == 0, "value": halts_unresolved},
        "reconcile_clean_30d": {"ok": reconcile_mismatches_last_30d == 0, "value": reconcile_mismatches_last_30d},
    }
    return GoLive(c)

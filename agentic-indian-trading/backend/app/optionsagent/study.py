"""Run a backtest the honest way: register the variant BEFORE looking at results, run base + 1.5x stress + a latency sensitivity,
then apply the validation gate. Returns a report that states what was and was not tested."""
from __future__ import annotations

from dataclasses import replace
from typing import Any, Dict, List, Optional

from ..validation.stats import GateResult, TrialLog, expectancy_ci, gate, sharpe
from .replay import BtCfg, BtResult, Snap, run_backtest
from .structure import OptCfg


def run_study(name: str, params: Dict[str, Any], snaps: List[Snap], master, bars_fn, iv_hist_fn, cfg: BtCfg, opt: Optional[OptCfg],
              trials: TrialLog, history_days: int, regimes: int, pbo: Optional[float] = None) -> Dict[str, Any]:
    n = trials.register(name, params, note="registered before results were computed")           # counted whether or not it looks good
    base = run_backtest(snaps, master, bars_fn, iv_hist_fn, cfg, opt)
    stress = run_backtest(snaps, master, bars_fn, iv_hist_fn, replace(cfg, stress=1.5, cost_k=1.5), opt)
    lag = run_backtest(snaps, master, bars_fn, iv_hist_fn, replace(cfg, latency=1), opt)
    trials.register(name + ":result", params, {"sharpe": sharpe(base.r), "mean_r": expectancy_ci(base.r).mean_r, "n": len(base.r)})
    g: GateResult = gate(base.r, stress.r, trials.count(), trials.sharpes(), history_days, regimes, pbo)
    return {"variant": n, "trials_so_far": trials.count(), "trial_log_intact": trials.verify(), "days": base.days,
            "base": {"n": len(base.r), "pnl": round(base.pnl, 2), "exp": expectancy_ci(base.r).__dict__, "cycles": base.cycles},
            "stress_1.5x": {"n": len(stress.r), "pnl": round(stress.pnl, 2), "exp": expectancy_ci(stress.r).__dict__},
            "latency_1_snapshot": {"n": len(lag.r), "pnl": round(lag.pnl, 2), "exp": expectancy_ci(lag.r).__dict__},
            "gate": {"passed": g.passed, "failing": g.failing(), "checks": g.checks}, "notes": base.notes}

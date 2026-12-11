"""Strategy validation: walk-forward windows, random-entry baseline, cost-stress and a hard deployment gate.
A profitable in-sample number is never enough: the gate rejects strategies that only look good on part of the data."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from ..config import TradingConfig
from ..database.models import StrategyStateRow
from ..database.session import Database
from ..strategies.base import Strategy
from .engine import Backtester, RandomEntry, compute_metrics, BacktestResult

MIN_TRADES = 30


def split_days(frames: Dict[str, pd.DataFrame], k: int) -> List[List]:
    days = sorted({d for df in frames.values() for d in df.index.date})
    n = len(days) // k
    return [days[i * n:(i + 1) * n if i < k - 1 else len(days)] for i in range(k)]


def slice_days(frames: Dict[str, pd.DataFrame], days: List) -> Dict[str, pd.DataFrame]:
    ds = set(days)
    return {s: df[[d in ds for d in df.index.date]] for s, df in frames.items()}


def buy_and_hold(index_df: Optional[pd.DataFrame]) -> Optional[float]:
    if index_df is None or index_df.empty:
        return None
    return round(float(index_df["close"].iloc[-1] / index_df["open"].iloc[0] - 1) * 100, 2)


def validate(strategy: Strategy, frames: Dict[str, pd.DataFrame], index_df: Optional[pd.DataFrame],
             cfg: TradingConfig, windows: int = 3, random_seeds: int = 5) -> Dict:
    bt = Backtester(cfg)
    full = bt.run(frames, [strategy], index_df)
    stress = bt.run(frames, [strategy], index_df, slippage_mult=2.0)
    per_window = []
    for days in split_days(frames, windows):
        sub = slice_days(frames, days)
        idx = index_df[[d in set(days) for d in index_df.index.date]] if index_df is not None else None
        r = bt.run(sub, [strategy], idx)
        per_window.append({"from": str(days[0]), "to": str(days[-1]), **r.metrics})
    # random baseline: same count of opportunities per day-bar, same exits and costs
    n_bars = max(1, sum(len(df) for df in frames.values()))
    prob = max(full.metrics["trades"], 5) / n_bars * 3
    stops = _stop_pcts(full, frames, strategy)
    base, base_trades = [], []
    for seed in range(random_seeds):
        rb = bt.run(frames, [RandomEntry(prob, seed, stops)], index_df)
        base.append(rb.metrics["net_pnl"]); base_trades.append(rb.metrics["trades"])
    oos = per_window[-1]
    m = full.metrics
    checks = {
        f"at least {MIN_TRADES} trades": m["trades"] >= MIN_TRADES,
        "profit factor >= 1.2 overall": (m["profit_factor"] or 0) >= 1.2,
        "last (out-of-sample) window profit factor >= 1.1": (oos["profit_factor"] or 0) >= 1.1 and oos["trades"] >= 5,
        "positive expectancy": m["expectancy"] > 0,
        "profitable in at least 2 of 3 windows": sum(w["net_pnl"] > 0 for w in per_window) >= 2,
        f"max drawdown within {cfg.max_drawdown_pct}%": abs(m["max_drawdown_pct"]) <= cfg.max_drawdown_pct,
        "beats random-entry baseline (baseline must have >= 5 trades)": float(np.mean(base_trades)) >= 5 and m["net_pnl"] > float(np.mean(base)),
        "still profitable with 2x slippage": stress.metrics["net_pnl"] > 0,
    }
    verdict = all(checks.values())
    return {"strategy": strategy.name, "overall": m, "stress_2x_slippage": stress.metrics, "windows": per_window,
            "random_baseline_net_mean": round(float(np.mean(base)), 2), "random_baseline_trades_mean": round(float(np.mean(base_trades)), 1),
            "random_baseline_net_range": [round(float(min(base)), 2), round(float(max(base)), 2)],
            "benchmark_buy_and_hold_pct": buy_and_hold(index_df), "checks": checks, "passed": verdict,
            "caveats": ["Universe is today's liquid names (survivorship bias)", "Broker-feed 5-minute history is ~60 days: one market regime",
                        "Small samples; a pass is necessary, not sufficient, for live trading"]}


def _stop_pcts(full, frames, strategy) -> List[float]:
    """Stop distances (% of entry price) the strategy actually used, recovered from its signals on the same data."""
    from ..strategies import indicators as ind
    from ..trading.types import MarketContext
    cfg, out = TradingConfig(), []
    if full.trades.empty:
        return out
    for sym in set(full.trades["symbol"]):
        d = ind.add_all(frames[sym])
        for ts in pd.to_datetime(full.trades[full.trades["symbol"] == sym]["entry_ts"]):
            prev = d.index[d.index < ts]
            if len(prev) < 2:
                continue
            i = d.index.get_loc(prev[-1])
            sg = strategy.evaluate(sym, d.iloc[:i + 1], MarketContext("BULLISH", 0.3, 0.6, "NORMAL", [], [], True), cfg)
            if sg:
                out.append((sg.entry - sg.stop) / sg.entry * 100)
    return out


def store_validation(db: Database, result: Dict) -> None:
    with db.session() as s:
        row = s.get(StrategyStateRow, result["strategy"])
        if row is None:
            row = StrategyStateRow(name=result["strategy"])
            s.add(row)
        row.validated, row.validation = bool(result["passed"]), result
        row.validated_at = datetime.now(timezone.utc)
        if not result["passed"]:
            row.approved = False                      # a failed re-validation revokes any earlier approval

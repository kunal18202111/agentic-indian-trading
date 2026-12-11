import pandas as pd
import pytest

from app.backtesting.engine import Backtester, RandomEntry, compute_metrics
from app.backtesting.validation import validate, split_days
from app.config import TradingConfig
from app.strategies.library import OpeningRangeBreakout, VWAPMomentum, EMATrendPullback
from tests.test_workflow import history, trending_day


def frames():
    days = ["2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02",
            "2026-12-03", "2026-12-04"]
    return {f"S{i}": history(1000 + 100 * i, days=tuple(days), seed_off=i) for i in range(4)}


CFG = TradingConfig(slippage_pct=0.0, min_risk_reward=1.0)


def test_backtest_runs_produces_consistent_trades_and_costs():
    r = Backtester(CFG).run(frames(), [OpeningRangeBreakout(), VWAPMomentum(), EMATrendPullback()])
    t = r.trades
    assert len(t) > 0
    assert ((t["net"] - (t["gross"] - t["charges"])).abs() < 1e-6).all()
    assert (t["charges"] > 0).all()
    assert (t["exit_ts"] >= t["entry_ts"]).all()
    assert set(t["reason"]) <= {"stop-loss", "trailing-stop", "target", "square-off", "momentum-reversal", "abnormal-volatility", "end-of-data"}
    assert r.metrics["trades"] == len(t)
    # never exceeds configured limits
    assert (t["notional"] <= CFG.capital * CFG.max_deployment_pct / 100 + 1).all()


def test_no_trades_when_bearish_index():
    f = frames()
    idx = history(24000, days=tuple(sorted({str(d) for d in f["S0"].index.date})))
    idx = idx.copy()
    idx[["open", "high", "low", "close"]] = idx[["open", "high", "low", "close"]].iloc[::-1].values       # falling market
    r = Backtester(CFG).run(f, [OpeningRangeBreakout()], idx)
    assert r.metrics["trades"] <= Backtester(CFG).run(f, [OpeningRangeBreakout()]).metrics["trades"]


def test_higher_slippage_never_helps():
    f = frames()
    a = Backtester(CFG).run(f, [OpeningRangeBreakout()]).metrics["net_pnl"]
    b = Backtester(CFG).run(f, [OpeningRangeBreakout()], slippage_mult=1.0).metrics["net_pnl"]
    cfg2 = CFG.model_copy(update={"slippage_pct": 0.2})
    c = Backtester(cfg2).run(f, [OpeningRangeBreakout()]).metrics["net_pnl"]
    assert a == b and c <= a


def test_deterministic():
    f = frames()
    a = Backtester(CFG).run(f, [VWAPMomentum()]).metrics
    b = Backtester(CFG).run(f, [VWAPMomentum()]).metrics
    assert a == b


def test_validation_report_structure_and_gate_rejects_weak_sample():
    f = frames()
    rep = validate(OpeningRangeBreakout(), f, None, CFG, windows=3, random_seeds=2)
    assert {"overall", "windows", "checks", "passed", "random_baseline_net_mean", "caveats"} <= set(rep)
    assert len(rep["windows"]) == 3
    assert rep["passed"] is False                      # a handful of synthetic trades must NOT pass the gate
    assert any(not v for v in rep["checks"].values())


def test_split_days_partitions_without_overlap():
    parts = split_days(frames(), 3)
    flat = [d for p in parts for d in p]
    assert len(flat) == len(set(flat)) == 9


def test_metrics_empty():
    from app.backtesting.engine import BacktestResult
    m = compute_metrics(BacktestResult(pd.DataFrame(), pd.Series(dtype=float), CFG, 0))
    assert m["trades"] == 0


def test_cost_multiplier_scales_charges_and_trades_carry_R():
    base = Backtester(CFG).run(frames(), [OpeningRangeBreakout(), VWAPMomentum()])
    hard = Backtester(CFG).run(frames(), [OpeningRangeBreakout(), VWAPMomentum()], cost_mult=1.5)
    assert len(base.trades) == len(hard.trades) > 0
    assert hard.trades["charges"].sum() == pytest.approx(base.trades["charges"].sum() * 1.5, rel=1e-6)
    assert hard.metrics["net_pnl"] < base.metrics["net_pnl"]
    t = base.trades
    assert (t["risk"] > 0).all() and ((t["r"] - t["net"] / t["risk"]).abs() < 1e-9).all()        # R = net / initial risk

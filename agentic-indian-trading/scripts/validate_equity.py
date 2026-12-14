"""STEP 2 - honest validation of the equity intraday strategies on the cached 5-minute data (59 days, 68 symbols).

What it does (nothing is tuned; the grid is fixed BEFORE any result is seen and every variant is counted):
  1. registers all 16 variants (4 strategies x min_stop {0.6,1.0}% x min_RR {1.5,2.5}) in a hash-chained trial log;
  2. runs each variant at base and at 1.5x costs AND 1.5x slippage (parallel, incremental saves);
  3. per variant: expectancy in R with a bootstrap CI, deflated Sharpe (N = real trial count), and the validation gate;
  4. PBO (CSCV) across the variants' daily P&L;
  5. nested purged walk-forward: pick the best variant on training days, score ONLY on the held-out days -> an unbiased estimate of
     "what you get if you do the selection I would do";
  6. random-entry controls with the same exits/risk engine.
   python scripts/validate_equity.py [--workers 9] [--resume]
Output: research/reports/step2_equity_validation.json  (+ equity_trials.jsonl). Research output, not a guarantee."""
import argparse, itertools, json, os, pickle, sys, time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
REP = ROOT / "research" / "reports"
OUT = REP / "step2_equity_validation.json"
RAW = REP / "step2_raw"                      # per-variant trade CSVs (so analysis can be redone without re-running)
STRATS = ["orb", "vwap_momentum", "ema_pullback", "breakdown_short"]
GRID = [{"strategy": s, "min_stop_pct": a, "min_rr": b} for s, a, b in itertools.product(STRATS, (0.6, 1.0), (1.5, 2.5))]
_G = {}


def vname(v): return f"{v['strategy']}|stop{v['min_stop_pct']}|rr{v['min_rr']}"


def _init():
    import warnings; warnings.filterwarnings("ignore")
    _G["frames"], _G["idx"] = pickle.load(open(REP / "learn200" / "data.pkl", "rb"))


def _run(v, stress, control_seed=None):
    from app.config import TradingConfig
    from app.backtesting.engine import Backtester, RandomEntry
    from app.strategies import base as sb
    from app.strategies.library import default_strategies, BreakdownShort
    sb.MIN_STOP_PCT, sb.MIN_RR = v["min_stop_pct"], v["min_rr"]
    cfg = TradingConfig(max_positions=4, min_stop_pct=v["min_stop_pct"], min_target_rr=v["min_rr"], momentum_reversal_exit=False)
    if control_seed is not None:
        strat = [RandomEntry(0.01, control_seed, [v["min_stop_pct"], v["min_stop_pct"] * 1.2, v["min_stop_pct"] * 1.5])]
    else:
        strat = [default_strategies()[v["strategy"]]]
    k = 1.5 if stress else 1.0
    r = Backtester(cfg).run(_G["frames"], strat, _G["idx"], slippage_mult=k, cost_mult=k)
    t = r.trades.copy()
    tag = ("control%s" % control_seed if control_seed is not None else vname(v)) + ("|stress" if stress else "")
    RAW.mkdir(parents=True, exist_ok=True)
    t.to_csv(RAW / (tag.replace("|", "_") + ".csv"), index=False)
    return tag, len(t)


def load(tag):
    p = RAW / (tag.replace("|", "_") + ".csv")
    return pd.read_csv(p, parse_dates=["entry_ts", "exit_ts"]) if p.exists() and p.stat().st_size > 5 else pd.DataFrame(columns=["net", "r", "exit_ts"])


def regimes(idx):
    d = idx["close"].groupby(idx.index.date).agg(["first", "last"]); ret = (d["last"] / d["first"] - 1) * 100
    lab = pd.Series(np.where(ret > 0.3, "up", np.where(ret < -0.3, "down", "flat")), index=ret.index)
    return lab.value_counts().to_dict(), int((lab.value_counts() >= 5).sum())


def analyse(trials):
    from app.validation.stats import expectancy_ci, deflated_sharpe, gate, pbo_cscv, purged_splits, sharpe
    frames, idx = pickle.load(open(REP / "learn200" / "data.pkl", "rb"))
    days = sorted({t.date() for d in frames.values() for t in d.index}); n_days = len(days)
    reg_counts, n_reg = regimes(idx)
    names = [vname(v) for v in GRID]
    rows, daily = {}, {}
    N = trials.count()
    ts_sharpes = [sharpe(load(vname(v))["r"].dropna().tolist()) for v in GRID]          # per-trade Sharpe of EVERY variant tried: the spread that deflation needs
    for v in GRID:
        n = vname(v); b, s = load(n), load(n + "|stress")
        rb, rs = b["r"].dropna().tolist(), s["r"].dropna().tolist()
        dd = b.groupby(pd.to_datetime(b["exit_ts"]).dt.date)["net"].sum() if len(b) else pd.Series(dtype=float)
        daily[n] = dd.reindex(days).fillna(0.0).values
        g = gate(rb, rs, N, ts_sharpes, n_days, n_reg, None)
        e0, e1 = expectancy_ci(rb), expectancy_ci(rs)
        rows[n] = {"trades": len(rb), "net_pnl": round(float(b["net"].sum()), 0) if len(b) else 0.0, "mean_R": round(e0.mean_r, 3), "R_ci95": [round(e0.lo, 3), round(e0.hi, 3)],
                   "win_rate": round(e0.win_rate * 100, 1), "profit_factor": round(e0.profit_factor, 2), "stress_net_pnl": round(float(s["net"].sum()), 0) if len(s) else 0.0,
                   "stress_mean_R": round(e1.mean_r, 3), "stress_R_ci95": [round(e1.lo, 3), round(e1.hi, 3)],
                   "DSR": round(deflated_sharpe(rs, N, ts_sharpes)["dsr"], 3), "gate_passed": g.passed, "gate_failing": g.failing()}
    M = np.column_stack([daily[n] for n in names])
    pbo = pbo_cscv(M, 8)
    # nested purged walk-forward on DAYS: choose the variant with the best training mean daily P&L, score it on held-out days
    oos_net, oos_picks = [], []
    for train, test in purged_splits(n_days, 4, purge=1, embargo=1):
        pick = int(np.argmax(M[train].sum(axis=0))); oos_picks.append(names[pick]); oos_net.append(float(M[test, pick].sum()))
    # held-out R for the picked variants
    oos_r = []
    for (train, test), pick in zip(purged_splits(n_days, 4, 1, 1), oos_picks):
        t = load(pick); td = {days[i] for i in test}
        sub = t[pd.to_datetime(t["exit_ts"]).dt.date.isin(td)]
        oos_r += sub["r"].dropna().tolist()
    e = expectancy_ci(oos_r)
    ctrl = {}
    for sd in (1, 2, 3):
        c = load(f"control{sd}")
        if len(c): ctrl[f"seed{sd}"] = {"trades": len(c), "net_pnl": round(float(c["net"].sum()), 0), "mean_R": round(float(c["r"].mean()), 3)}
    best = max(rows, key=lambda k: rows[k]["mean_R"])
    return {"data": {"days": n_days, "symbols": len(frames), "regimes": reg_counts, "regimes_with_5plus_days": n_reg},
            "trials_registered": N, "trial_log_intact": trials.verify(), "variants": rows, "best_in_sample": {"name": best, **rows[best]},
            "PBO": pbo, "nested_walk_forward": {"picks": oos_picks, "oos_net_per_fold": [round(x) for x in oos_net], "oos_total_net": round(sum(oos_net)),
                                                "oos_trades": e.n, "oos_mean_R": round(e.mean_r, 3), "oos_R_ci95": [round(e.lo, 3), round(e.hi, 3)]},
            "random_controls": ctrl, "any_variant_passes_gate": any(r["gate_passed"] for r in rows.values())}


def main():
    from app.validation.stats import TrialLog
    ap = argparse.ArgumentParser(); ap.add_argument("--workers", type=int, default=9); ap.add_argument("--analyse-only", action="store_true"); a = ap.parse_args()
    trials = TrialLog(REP / "equity_trials.jsonl")
    for v in GRID: trials.register_once(vname(v), v, note="step2 equity grid, registered before running")
    if not a.analyse_only:
        jobs = [(v, st, None) for v in GRID for st in (False, True)] + [(GRID[0], False, sd) for sd in (1, 2, 3)]
        todo = [j for j in jobs if not (RAW / ((("control%s" % j[2] if j[2] else vname(j[0])) + ("|stress" if j[1] else "")).replace("|", "_") + ".csv")).exists()]
        t0 = time.time(); print(f"{len(todo)} runs to do on {a.workers} workers", flush=True)
        with ProcessPoolExecutor(a.workers, initializer=_init) as ex:
            fs = {ex.submit(_run, *j): j for j in todo}
            for f in as_completed(fs):
                try:
                    tag, n = f.result()
                except Exception as e:
                    print('  FAILED', fs[f], repr(e), flush=True); continue
                print(f"  done {tag}: {n} trades  [{time.time() - t0:.0f}s]", flush=True)
    res = analyse(trials)
    for n, r in res["variants"].items():
        if not any(x.get("name") == n + ":result" for x in trials._rows()):
            trials.register(n + ":result", {}, {"mean_R": r["mean_R"], "n": r["trades"]})
    OUT.write_text(json.dumps(res, indent=1, default=str)); print(json.dumps({k: res[k] for k in ("data", "PBO", "nested_walk_forward", "random_controls", "any_variant_passes_gate", "best_in_sample")}, indent=1, default=str))


if __name__ == "__main__":
    main()

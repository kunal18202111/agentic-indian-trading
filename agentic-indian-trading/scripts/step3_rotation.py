"""Step 3: momentum rotation vs benchmark after delivery costs and Indian tax, with a random-selection control.
Data: research/reports/daily.pkl (148 CURRENT liquid names => SURVIVORSHIP-BIASED; results are an UPPER bound). Replace with a BhavStore panel
(fetch_bhavcopy.py, owner-run) for a point-in-time universe. Benchmark: --bench-csv (Nifty200 Momentum 30 TRI, columns date,close) else Nifty 50 PRICE.
All 12 variants are registered in a hash-chained TrialLog; none is tuned after viewing results."""
import argparse, itertools, json, pickle, sys
from pathlib import Path
import numpy as np, pandas as pd
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "backend"))
from app.data.bhavcopy import PITUniverse
from app.research.rotation_bt import RotCfg, Costs, run_rotation, random_control
from app.validation.stats import TrialLog

ap = argparse.ArgumentParser(); ap.add_argument("--bench-csv"); ap.add_argument("--seeds", type=int, default=15); ap.add_argument("--universe-n", type=int, default=100)
a = ap.parse_args()
frames, nifty = pickle.load(open(ROOT / "research/reports/daily.pkl", "rb"))
close = pd.DataFrame({s: f["close"] for s, f in frames.items()}).sort_index()
value = pd.DataFrame({s: f["close"] * f["volume"] for s, f in frames.items()}).reindex(close.index)
if a.bench_csv:
    b = pd.read_csv(a.bench_csv, parse_dates=["date"]).set_index("date")["close"]; bname = "TRI csv"
else:
    b = nifty["close"]; bname = "Nifty 50 PRICE (no dividends: understates a TRI by ~1.2%/yr)"
b.index = pd.to_datetime(b.index).tz_localize(None); close.index = pd.to_datetime(close.index).tz_localize(None); value.index = close.index
pit = PITUniverse(close, value); uni = lambda d: pit.at(d, n=a.universe_n)
start = close.index[300]
log = TrialLog(ROOT / "research/reports/rotation_trials.jsonl")
rows = []
for n, lb, flt in itertools.product([10, 20, 30], [126, 252], [True, False]):
    cfg = RotCfg(top_n=n, lookback=lb, use_filter=flt)
    name = f"rot|n{n}|lb{lb}|f{int(flt)}"; log.register_once(name, {"n": n, "lb": lb, "filter": flt})
    r = run_rotation(close, uni, b, cfg, start=start); r15 = run_rotation(close, uni, b, RotCfg(top_n=n, lookback=lb, use_filter=flt, costs=Costs(k=1.5)), start=start)
    ctl = random_control(close, uni, b, cfg, seeds=a.seeds, start=start)
    s = r.stats
    rows.append({"variant": name, "cagr": s["cagr_pct"], "cagr_pretax": s["cagr_pre_tax_pct"], "cagr_k1.5": r15.stats["cagr_pct"], "maxdd": s["max_dd_pct"],
                 "bench_cagr": s["bench_cagr_pct"], "bench_dd": s["bench_max_dd_pct"], "turnover_pct_yr": s["turnover_per_year_pct"], "costs": s["costs_total"], "tax": s["tax_total"],
                 "random_cagr_mean": float(np.mean(ctl)), "random_cagr_p90": float(np.percentile(ctl, 90)), "beats_random_p90": s["cagr_pct"] > float(np.percentile(ctl, 90)),
                 "beats_bench": s["cagr_pct"] > s["bench_cagr_pct"], "years": s["years"]})
    print(name, {k: round(v, 1) if isinstance(v, float) else v for k, v in rows[-1].items() if k != "variant"}, flush=True)
df = pd.DataFrame(rows)
out = {"benchmark": bname, "trials": log.count(), "survivorship_biased": True, "dividends_in_strategy": False,
       "variants_beating_bench_and_random_p90_after_1.5x_costs": int(((df["cagr_k1.5"] > df["bench_cagr"]) & df["beats_random_p90"]).sum()), "rows": rows}
(ROOT / "research/reports/step3_rotation.json").write_text(json.dumps(out, indent=1, default=float))
print("\nbenchmark:", bname, "| trials:", log.count()); print("pass (beats bench AND random p90, at 1.5x costs):", out["variants_beating_bench_and_random_p90_after_1.5x_costs"], "/ 12")

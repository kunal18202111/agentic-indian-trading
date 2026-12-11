"""Step 4 run: 8 fixed swing variants on daily.pkl (148 current names: SURVIVORSHIP-BIASED, upper bound), 10y, NSE delivery costs.
Reports per variant: month-clustered CI of mean R at base and 1.5x costs, DSR with the logged trial count, PBO across variants, first-vs-second-half
stability, random-entry control, and a Rs 50k portfolio replay. Events calendar is NOT supplied, so the event filter is reported as untested."""
import itertools, json, pickle, sys
from pathlib import Path
import numpy as np, pandas as pd
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "backend"))
from app.research.swing import SwingCfg, symbol_trades, clustered_ci, portfolio
from app.research.rotation_bt import Costs
from app.validation.stats import TrialLog, deflated_sharpe, pbo_cscv, sharpe, gate

frames, nifty = pickle.load(open(ROOT / "research/reports/daily.pkl", "rb"))
for f in list(frames.values()) + [nifty]:
    f.index = pd.to_datetime(f.index).tz_localize(None)
up = nifty["close"] > nifty["close"].rolling(200).mean()
log = TrialLog(ROOT / "research/reports/swing_trials.jsonl")
variants = ([("breakout", n, 2.0, rg) for n in (20, 55) for rg in (True, False)] + [("pullback", 5, am, rg) for am in (2.0, 3.0) for rg in (True, False)])
trades, rows, monthly = {}, [], {}
for kind, n, am, rg in variants:
    name = f"{kind}|n{n}|atr{am}|reg{int(rg)}"; log.register_once(name, {"kind": kind, "n": n, "atr": am, "regime": rg})
    cfg = SwingCfg(kind=kind, n=n, atr_mult=am, regime=rg); cs = SwingCfg(kind=kind, n=n, atr_mult=am, regime=rg, costs=Costs(k=1.5))
    tr = [t for s, f in frames.items() for t in symbol_trades(s, f, up, cfg)]; ts = [t for s, f in frames.items() for t in symbol_trades(s, f, up, cs)]
    trades[name] = tr
    df = pd.DataFrame(tr); df["m"] = pd.to_datetime(df["entry_date"]).dt.to_period("M")
    monthly[name] = df.groupby("m")["r"].sum()
    mid = pd.Timestamp("2022-01-01"); h1 = df[pd.to_datetime(df.entry_date) < mid]["r"].mean(); h2 = df[pd.to_datetime(df.entry_date) >= mid]["r"].mean()
    # random-entry control: same exits, entries on a random 3% of days above the 200SMA
    rng = np.random.default_rng(1); ctl = []
    for s, f in list(frames.items())[:60]:
        m = pd.Series(rng.random(len(f)) < 0.03, index=f.index); ctl += [t["r"] for t in symbol_trades(s, f, up, cfg, entry_mask=m)]
    ci, cs_ci = clustered_ci(tr), clustered_ci(ts)
    rows.append({"variant": name, "n": ci["n"], "meanR": ci["mean"], "ci": (ci["lo"], ci["hi"]), "meanR_1.5x": cs_ci["mean"], "ci_1.5x": (cs_ci["lo"], cs_ci["hi"]),
                 "h1": h1, "h2": h2, "control_meanR": float(np.mean(ctl)), "win%": float((df.r > 0).mean() * 100), "avg_hold": float(df.hold.mean()),
                 "gap_stop%": float((df.why == "gap_stop").mean() * 100), "port50k": portfolio(tr), "_r": df.r.values, "_rs": pd.DataFrame(ts).r.values})
    print(name, {k: (round(v, 3) if isinstance(v, float) else v) for k, v in rows[-1].items() if not k.startswith("_")}, flush=True)
M = pd.DataFrame(monthly).fillna(0.0); pbo = pbo_cscv(M.values, n_splits=8)
sr = [sharpe(r["_r"]) for r in rows]
for r in rows:
    r["dsr"] = deflated_sharpe(r["_rs"], log.count(), sr)["dsr"]
    r["gate"] = gate(r["_r"], r["_rs"], log.count(), sr, history_days=2500, regimes=3, pbo=pbo["pbo"], min_trades=100).passed
out = {"trials": log.count(), "pbo": pbo, "survivorship_biased": True, "event_filter_tested": False,
       "rows": [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]}
Path(ROOT / "research/reports/step4_swing.json").write_text(json.dumps(out, indent=1, default=str))
print("\nPBO", pbo, "| trials", log.count(), "| gate passes:", [r["variant"] for r in rows if r["gate"]])

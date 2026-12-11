"""Validation of the SHORT strategy (and the long strategies for comparison) on the cached 59-day, 4-month-old-free 5-minute data.
Same engine, costs, risk engine, exits as live. Reports: pooled result, first-half vs second-half (out-of-sample), random-short
baseline with the same stop structure, slippage stress, and a bootstrap 95% CI on net expectancy per trade."""
import json, pickle, sys, pathlib, os
import numpy as np, pandas as pd
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.config import TradingConfig
from app.backtesting.engine import Backtester, RandomEntry
from app.strategies import base as sb
from app.strategies.base import Strategy
from app.strategies.library import BreakdownShort, default_strategies

DATA = os.environ.get("DATA", "data.pkl")
SUF = os.environ.get("SUFFIX", "")
frames, idx = pickle.load(open(ROOT / "research" / "reports" / "learn200" / DATA, "rb"))
sb.MIN_STOP_PCT, sb.MIN_RR = 1.0, 2.5
cfg = TradingConfig(max_positions=4, min_stop_pct=1.0, min_target_rr=2.5, momentum_reversal_exit=False)


class RandomShort(Strategy):
    name = "random_short"; min_bars = 30
    def __init__(self, prob, seed, stops):
        self.prob, self.rng, self.stops = prob, np.random.default_rng(seed), stops
    def evaluate(self, symbol, df, ctx, c):
        bar = self._ready(df, ctx, c, short=True)
        if bar is None or self.rng.random() > self.prob: return None
        px = float(bar["close"]); stop = px * (1 + float(self.rng.choice(self.stops)) / 100)
        return self._build_short(symbol, df, stop, ["random short baseline"])


def save():
    json.dump(out, open(ROOT / "research" / "reports" / f"validate_short{SUF}.json", "w"), indent=1, default=str)
    print("saved", list(out), flush=True)


def run(strats, fr=None, ix=None, slip=1.0):
    return Backtester(cfg).run(fr or frames, strats, ix if ix is not None else idx, slippage_mult=slip)


def summ(r):
    m, t = r.metrics, r.trades
    ci = None
    if len(t) >= 20:
        rng = np.random.default_rng(1); v = t["net"].values
        b = [rng.choice(v, len(v)).mean() for _ in range(2000)]; ci = [round(float(np.percentile(b, 2.5)), 1), round(float(np.percentile(b, 97.5)), 1)]
    return {"trades": int(m["trades"]), "net_pnl": round(m["net_pnl"], 0), "win_rate": round(m["win_rate"], 1), "profit_factor": round(m["profit_factor"], 2),
            "expectancy_per_trade": round(m["expectancy"], 1), "expectancy_95ci": ci, "max_dd_pct": round(m["max_drawdown_pct"], 1), "charges": round(m["charges"], 0)}


def halves():
    days = sorted({t.date() for d in frames.values() for t in d.index}); mid = days[len(days) // 2]
    a = {s: d[d.index.date < mid] for s, d in frames.items()}; b = {s: d[d.index.date >= mid] for s, d in frames.items()}
    ia, ib = idx[idx.index.date < mid], idx[idx.index.date >= mid]
    return (a, ia), (b, ib), mid


out = {"symbols": len(frames), "days": len({t.date() for d in frames.values() for t in d.index}), "cfg": {"min_stop_pct": 1.0, "min_rr": 2.5}}
short = run([BreakdownShort()]); out["short_pooled"] = summ(short); save()
if len(short.trades):
    out["short_exit_reasons"] = short.trades["reason"].value_counts().to_dict()
    stops = ((short.trades["exit"] - short.trades["entry"]).abs() / short.trades["entry"] * 100).clip(0.5, 1.5).tolist()
else:
    stops = [1.0]
(a, ia), (b, ib), mid = halves()
out["short_first_half"] = summ(run([BreakdownShort()], a, ia)); save()
out["short_second_half(out_of_sample)"] = summ(run([BreakdownShort()], b, ib)); save()
p = max(0.002, min(0.05, 0.01))
rs = [summ(run([RandomShort(p, s, [1.0, 1.2, 1.5])])) for s in (1, 2, 3)]
out["random_short_baseline_3seeds"] = rs; save()
out["short_stress_slippage_x2"] = summ(run([BreakdownShort()], slip=2.0)); out["short_stress_slippage_x3"] = summ(run([BreakdownShort()], slip=3.0)); save()
longs = [s for s in default_strategies().values() if s.name != "breakdown_short"]
out["longs_pooled"] = summ(run(longs)); save()
out["long_plus_short"] = summ(run(longs + [BreakdownShort()])); save()
print(json.dumps(out, indent=1, default=str))

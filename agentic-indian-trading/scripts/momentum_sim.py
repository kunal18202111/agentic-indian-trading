"""Monthly momentum rotation, Rs 50,000, 2017-2026, ~148 liquid NSE stocks. At each month-end rank stocks by lookback return
(skipping the latest month), hold the top N equal-weight until next month-end; optional NIFTY>EMA200 filter (else cash).
Costs charged on turnover only. Survivorship bias applies (today's liquid names): results are upper bounds."""
import sys, pathlib, json
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from daily_research import fetch

def run(C, nifty, top_n, lookback, skip, cost, filt, start=None, end=None):
    px = C.copy()
    me = px.resample("ME").last().index; dates = [px.index[px.index.get_indexer([d], method="ffill")[0]] for d in me]
    n = nifty["close"].reindex(px.index).ffill(); up = n > n.ewm(span=200, adjust=False).mean()
    cap, hold, eq = 50_000.0, {}, []
    idx = px.index
    last_reb = None; reb = set(dates)
    for i, d in enumerate(idx):
        if start is not None and d < start: continue
        if end is not None and d > end: break
        # mark to market
        if hold: cap_mtm = sum(q * px.at[d, s] for s, q in hold.items() if not np.isnan(px.at[d, s])) + cap_cash
        else: cap_mtm = cap
        if d in reb and i > lookback + skip:
            pos_total = cap_mtm
            lb, sk = idx[i - lookback], idx[i - skip]
            mom = (px.loc[sk] / px.loc[lb] - 1).dropna()
            tgt = [] if (filt and not up.loc[d]) else list(mom.sort_values(ascending=False).index[:top_n])
            old = dict(hold); per = pos_total / top_n if tgt else 0
            new = {s: per / px.at[d, s] for s in tgt}
            turn = sum(abs(new.get(s, 0) * px.at[d, s] - old.get(s, 0) * px.at[d, s]) for s in set(new) | set(old) if not np.isnan(px.at[d, s]))
            pos_total -= turn * cost / 100
            per = pos_total / top_n if tgt else 0
            hold = {s: per / px.at[d, s] for s in tgt}; cap_cash = pos_total - sum(hold[s] * px.at[d, s] for s in hold)
            cap_mtm = pos_total
        elif not hold:
            cap_cash = cap_mtm if 'cap_cash' not in dir() else cap_cash
        eq.append((d, cap_mtm)); cap = cap_mtm
    e = pd.Series(dict(eq)); yrs = (e.index[-1] - e.index[0]).days / 365.25
    nn = nifty["close"].reindex(e.index).ffill()
    return {"final": round(e.iloc[-1]), "CAGR%": round(((e.iloc[-1] / e.iloc[0]) ** (1 / yrs) - 1) * 100, 1), "maxDD%": round(((e / e.cummax()) - 1).min() * 100, 1),
            "NIFTY_CAGR%": round(((nn.iloc[-1] / nn.iloc[0]) ** (1 / yrs) - 1) * 100, 1), "NIFTY_maxDD%": round(((nn / nn.cummax()) - 1).min() * 100, 1)}

data, nifty = fetch()
C = pd.DataFrame({s: d["close"] for s, d in data.items()}).sort_index().ffill()
import os
if os.environ.get("LARGE"):
    big = [l.strip() for l in open(pathlib.Path(__file__).resolve().parents[1] / "universe" / "universe.txt") if l.strip() and not l.startswith("#")]
    C = C[[c for c in C.columns if c in big]]; print("large-cap subset:", C.shape[1], "stocks")
cap_cash = 50_000.0
out = {}
tz = nifty.index.tz
for label, st, en in (("ALL 2017-2026", None, None), ("2017-2021", pd.Timestamp("2017-01-01", tz=tz), pd.Timestamp("2021-12-31", tz=tz)), ("2022-2026", pd.Timestamp("2022-01-01", tz=tz), pd.Timestamp("2026-12-31", tz=tz))):
    for top_n, lb, filt in ((5, 252, True), (10, 252, True), (10, 126, True)):
        cap_cash = 50_000.0
        r = run(C, nifty, top_n, lb, 21, 0.30, filt, st, en); out[f"{label}_top{top_n}_lb{lb}"] = r
        print(f"{label:14} top {top_n:>2} lb {lb}d filter: CAGR {r['CAGR%']:>5}% maxDD {r['maxDD%']:>6}% | NIFTY CAGR {r['NIFTY_CAGR%']}% maxDD {r['NIFTY_maxDD%']}%")
json.dump(out, open("research/reports/momentum_sim_check.json", "w"), indent=1)

"""Rs 50,000 portfolio simulation of the daily pullback swing setup (NIFTY>EMA200 filter), 2017-2026, ~148 liquid stocks.
Signal on close of day t -> buy at open of t+1. Exits: stop (2.5 ATR, intraday, gap-aware), RSI14>60 at close, 12-day time stop.
Position size = risk% of CURRENT equity / stop distance, capped at equity/max_positions per name and by cash (no leverage).
Costs: half of the round-trip % charged on each side (delivery STT/stamp/exchange/GST + slippage). Most-oversold signals fill free slots first.
Survivorship bias applies (today's liquid names). Research only: NOT a promise, overnight holding is currently disabled in the platform."""
import sys, pathlib, json
import numpy as np, pandas as pd
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from daily_research import fetch, ind

CAP = 50_000.0


def sim(D, nifty, max_pos=4, risk_pct=1.0, cost=0.30, stop_atr=2.5, max_hold=12, rsi_exit=60, start=None, end=None, rank='oversold'):
    rng = np.random.default_rng(5)
    cal = nifty.index
    if start: cal = cal[cal >= start]
    if end: cal = cal[cal <= end]
    A = {s: {k: d[k].reindex(cal).values for k in ("open", "high", "low", "close", "rsi14", "atr", "ema50", "ema200", "mkt_up")} for s, d in D.items()}
    for s, d in D.items(): A[s]["sig"] = ((d.close > d.ema50) & (d.ema50 > d.ema200) & (d.rsi14 < 45) & d.mkt_up).reindex(cal).fillna(False).values
    cash, pos, pend, eq, trades = CAP, {}, [], [], []
    half = cost / 200.0
    for t in range(len(cal)):
        # 1. entries decided at close t-1 -> open t
        equity_open = cash + sum(p["qty"] * (A[s]["open"][t] if not np.isnan(A[s]["open"][t]) else p["entry"]) for s, p in pos.items())
        for s, atr_prev in pend:
            o = A[s]["open"][t]
            if s in pos or np.isnan(o) or len(pos) >= max_pos: continue
            e = o * (1 + half); stop = e - stop_atr * atr_prev
            if stop <= 0: continue
            qty = int(min(equity_open * risk_pct / 100 / (e - stop), equity_open / max_pos / e, cash / e))
            if qty < 1: continue
            cash -= qty * e; pos[s] = dict(qty=qty, entry=e, stop=stop, t0=t)
        pend = []
        # 2. exits on bar t
        for s in list(pos):
            p, a = pos[s], A[s]
            if np.isnan(a["close"][t]): continue
            ex = why = None
            if a["low"][t] <= p["stop"]: ex, why = min(a["open"][t], p["stop"]), "stop"
            elif a["rsi14"][t] > rsi_exit: ex, why = a["close"][t], "target"
            elif t - p["t0"] >= max_hold: ex, why = a["close"][t], "time"
            if ex is not None:
                ex *= (1 - half); cash += p["qty"] * ex
                trades.append(dict(sym=s, entry_dt=cal[p["t0"]], exit_dt=cal[t], pnl=p["qty"] * (ex - p["entry"]), pnl_pct=(ex / p["entry"] - 1) * 100, why=why))
                del pos[s]
        # 3. mark to market, then signals for tomorrow
        eq.append(cash + sum(p["qty"] * (A[s]["close"][t] if not np.isnan(A[s]["close"][t]) else p["entry"]) for s, p in pos.items()))
        if len(pos) < max_pos:
            cands = sorted([({'oversold': A[s]['rsi14'][t], 'highrsi': -A[s]['rsi14'][t], 'random': rng.random()}[rank], s, A[s]["atr"][t]) for s in A if A[s]["sig"][t] and s not in pos and not np.isnan(A[s]["atr"][t])])
            pend = [(s, atr) for _, s, atr in cands]
    eq = pd.Series(eq, index=cal); tr = pd.DataFrame(trades)
    yrs = (cal[-1] - cal[0]).days / 365.25; dd = ((eq / eq.cummax()) - 1).min() * 100
    n = nifty["close"].reindex(cal).ffill()
    ann = eq.resample("YE").last().pct_change(); ann.iloc[0] = eq.resample("YE").last().iloc[0] / CAP - 1
    return {"final": round(eq.iloc[-1]), "total_ret%": round((eq.iloc[-1] / CAP - 1) * 100, 1), "CAGR%": round(((eq.iloc[-1] / CAP) ** (1 / yrs) - 1) * 100, 1),
            "maxDD%": round(dd, 1), "trades": len(tr), "win%": round((tr.pnl > 0).mean() * 100, 1) if len(tr) else 0,
            "avg_pnl_Rs": round(tr.pnl.mean(), 1) if len(tr) else 0, "PF": round(tr.pnl[tr.pnl > 0].sum() / -tr.pnl[tr.pnl <= 0].sum(), 2) if len(tr) else 0,
            "NIFTY_CAGR%": round(((n.iloc[-1] / n.iloc[0]) ** (1 / yrs) - 1) * 100, 1), "by_year%": {str(k.year): round(v * 100, 1) for k, v in ann.items()}}, eq, tr


def main():
    data, nifty = fetch(); D = {s: ind(d, nifty) for s, d in data.items()}
    out = {}
    for mp, rk, c in [(4, 1.0, .30), (4, 0.5, .30), (5, 1.0, .30), (3, 1.0, .30), (4, 1.0, .50), (6, 0.75, .30)]:
        r, eq, tr = sim(D, nifty, mp, rk, c); out[f"maxpos{mp}_risk{rk}_cost{c}"] = r
        print(f"max_pos {mp} risk {rk}% cost {c}%: Rs 50,000 -> Rs {r['final']:,}  ({r['total_ret%']}%, CAGR {r['CAGR%']}% vs NIFTY {r['NIFTY_CAGR%']}%)  maxDD {r['maxDD%']}%  trades {r['trades']} win {r['win%']}% PF {r['PF']}")
        print("    by year:", r["by_year%"])
    for rk_ in ("highrsi", "random"):
        r, _, _ = sim(D, nifty, 4, 1.0, .30, rank=rk_)
        print(f"rank={rk_}: CAGR {r['CAGR%']}% maxDD {r['maxDD%']}% trades {r['trades']} win {r['win%']}% PF {r['PF']} final Rs {r['final']:,}"); out[f"rank_{rk_}"] = r
    # out-of-sample style split with the base config
    for a, b in (("2017", "2021"), ("2022", "2026")):
        r, _, _ = sim(D, nifty, 4, 1.0, .30, start=pd.Timestamp(f"{a}-01-01", tz=nifty.index.tz), end=pd.Timestamp(f"{b}-12-31", tz=nifty.index.tz))
        print(f"base config {a}-{b}: CAGR {r['CAGR%']}% maxDD {r['maxDD%']}% trades {r['trades']} win {r['win%']}% (NIFTY {r['NIFTY_CAGR%']}%)"); out[f"split_{a}_{b}"] = r
    json.dump(out, open(pathlib.Path(__file__).resolve().parents[1] / "research/reports/portfolio_sim.json", "w"), indent=1, default=str)


if __name__ == "__main__":
    main()

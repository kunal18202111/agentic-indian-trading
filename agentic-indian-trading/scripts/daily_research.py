"""Daily-bar swing research over ~9 years and ~150 liquid NSE stocks (thousands of trades, not hundreds).
Signal on a day's CLOSE, entry at the NEXT open (+slippage), exits evaluated on daily bars; stop hit intraday fills at the stop
(gap-down fills at the open). One position per stock at a time. Costs: round-trip % of notional (delivery STT 0.2% + stamp/exchange/GST
+ slippage ~ 0.30%), stressed at 0.50%. Per-trade statistics: NOT a portfolio simulation (ignores capital limits).
Caveats: survivorship bias (today's liquid names), prices are NOT split/dividend adjusted unless the feed adjusts them (check before trusting long histories). Research only -- overnight holding is currently DISABLED in
the platform config, so nothing here is tradeable until you decide that and it passes paper validation."""
import sys, pathlib, pickle, json
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))
import numpy as np, pandas as pd
from app.market_data.factory import make_md

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "research" / "reports"; CACHE = OUT / "daily.pkl"
syms = list(dict.fromkeys(l.strip() for f in ("universe.txt", "universe_wide_extra.txt") for l in open(ROOT / "universe" / f) if l.strip() and not l.startswith("#")))


md = make_md()


def fetch():
    if CACHE.exists(): return pickle.load(open(CACHE, "rb"))
    data = {}
    for s in syms:
        try:
            d = md.candles(s, "1d", 2000).dropna()          # exchange feed; ~2000 days is the most Angel returns per request
            if len(d) > 800: data[s] = d
        except Exception: pass
    n = md.index_candles("NIFTY 50", "1d", 2000).dropna()
    pickle.dump((data, n), open(CACHE, "wb")); return data, n


def ind(d, nifty):
    c = d["close"]; d = d.copy()
    d["ema20"], d["ema50"], d["ema200"], d["sma5"] = c.ewm(span=20, adjust=False).mean(), c.ewm(span=50, adjust=False).mean(), c.ewm(span=200, adjust=False).mean(), c.rolling(5).mean()
    def rsi(n, a):
        dl = c.diff(); up = dl.clip(lower=0).ewm(alpha=a, adjust=False).mean(); dn = (-dl.clip(upper=0)).ewm(alpha=a, adjust=False).mean(); return 100 - 100 / (1 + up / dn.replace(0, 1e-9))
    d["rsi2"], d["rsi14"] = rsi(2, .5), rsi(14, 1 / 14)
    tr = pd.concat([d["high"] - d["low"], (d["high"] - c.shift()).abs(), (d["low"] - c.shift()).abs()], axis=1).max(axis=1); d["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    d["hh55"], d["ll10"] = d["high"].rolling(55).max().shift(), d["low"].rolling(10).min().shift()
    nc = nifty["close"].reindex(d.index).ffill(); d["mkt_up"] = (nc > nc.ewm(span=200, adjust=False).mean())
    return d.dropna()


SETUPS = {
    # name: (entry mask, exit rule, stop ATR multiple, max hold days)
    "rsi2_dip":   (lambda d: (d.close > d.ema200) & (d.rsi2 < 10), "sma5", 3.0, 10),
    "pullback":   (lambda d: (d.close > d.ema50) & (d.ema50 > d.ema200) & (d.rsi14 < 45), "rsi60", 2.5, 12),
    "breakout55": (lambda d: (d.close > d.hh55) & (d.close > d.ema200), "ll10", 3.0, 40),
}


def run(d, mask, exit_rule, stop_atr, max_hold, cost, regime=False):
    o, h, l, c = d.open.values, d.high.values, d.low.values, d.close.values
    sig = mask.values & (d.mkt_up.values if regime else True)
    out, i, n = [], 0, len(d)
    while i < n - 2:
        if not sig[i]: i += 1; continue
        e = o[i + 1] * 1.0005; stop = e - stop_atr * d.atr.values[i]; j = i + 1; ex = None
        while j < n:
            if l[j] <= stop: ex, why = min(o[j], stop) * 0.9995, "stop"; break
            held = j - (i + 1)
            if exit_rule == "sma5" and c[j] > d.sma5.values[j]: ex, why = c[j] * 0.9995, "target"; break
            if exit_rule == "rsi60" and d.rsi14.values[j] > 60: ex, why = c[j] * 0.9995, "target"; break
            if exit_rule == "ll10" and c[j] < d.ll10.values[j]: ex, why = c[j] * 0.9995, "trail"; break
            if held >= max_hold: ex, why = c[j] * 0.9995, "time"; break
            j += 1
        if ex is None: break
        out.append((d.index[i + 1], j - i, (ex / e - 1) * 100 - cost, why)); i = j + 1
    return out


def stats(tr):
    if not tr: return {"n": 0}
    r = np.array([t[2] for t in tr]); w, l = r[r > 0], r[r <= 0]; p = len(w) / len(r)
    rng = np.random.default_rng(0); b = [rng.choice(r, len(r)).mean() for _ in range(2000)]
    return {"n": len(r), "win%": round(p * 100, 1), "win_ci": round(1.96 * (p * (1 - p) / len(r)) ** .5 * 100, 1), "avg_net%": round(r.mean(), 3),
            "avg_ci": [round(float(np.percentile(b, 2.5)), 3), round(float(np.percentile(b, 97.5)), 3)],
            "PF": round(float(w.sum() / -l.sum()), 2) if l.sum() < 0 else None, "avg_win%": round(w.mean(), 2) if len(w) else 0, "avg_loss%": round(l.mean(), 2) if len(l) else 0,
            "avg_hold_d": round(float(np.mean([t[1] for t in tr])), 1)}


def main():
    data, nifty = fetch(); D = {s: ind(d, nifty) for s, d in data.items()}
    print(f"{len(D)} stocks, {min(d.index[0] for d in D.values()).date()} .. {max(d.index[-1] for d in D.values()).date()}\n")
    res = {}
    split = pd.Timestamp("2022-01-01")
    for name, (m, ex, st, mh) in SETUPS.items():
        for regime in (False, True):
            for cost in (0.30, 0.50):
                tr = [t for s, d in D.items() for t in run(d, m(d), ex, st, mh, cost, regime)]
                a, b = [t for t in tr if t[0] < split], [t for t in tr if t[0] >= split]
                key = f"{name}{' +mktfilter' if regime else ''} cost{cost}"
                res[key] = {"all": stats(tr), "2017-2021": stats(a), "2022-2026": stats(b)}
                s, sa, sb = res[key]["all"], res[key]["2017-2021"], res[key]["2022-2026"]
                if s["n"]: print(f"{key:36} n={s['n']:>5} win {s['win%']:>5}%±{s['win_ci']} avg {s['avg_net%']:>6}%/trade PF {s['PF']} | old avg {sa.get('avg_net%')} new avg {sb.get('avg_net%')}")
    # random-entry baseline using the rsi2 exits (uptrend days only)
    rng = np.random.default_rng(1); m, ex, st, mh = SETUPS["rsi2_dip"]; tr = []
    for s, d in D.items():
        mask = (d.close > d.ema200) & pd.Series(rng.random(len(d)) < 0.02, index=d.index); tr += run(d, mask, ex, st, mh, 0.30)
    res["random(uptrend, rsi2 exits) cost0.3"] = {"all": stats(tr)}; s = res["random(uptrend, rsi2 exits) cost0.3"]["all"]
    print(f"{'RANDOM baseline':36} n={s['n']:>5} win {s['win%']:>5}%±{s['win_ci']} avg {s['avg_net%']:>6}%/trade PF {s['PF']}")
    json.dump(res, open(OUT / "daily_research.json", "w"), indent=1, default=str)


if __name__ == "__main__":
    main()

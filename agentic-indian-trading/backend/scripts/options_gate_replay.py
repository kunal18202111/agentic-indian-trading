"""Replay the research gate's GLOBAL-CUES check (app/desk/globalcues.score) against history. Trades come from the same chain as options_replay (direction held 2 scans ->
hand review GO or lower-bar GO -> premium stop/target) at the current review thresholds. For each trading day the global score is rebuilt from Yahoo daily
closes dated BEFORE that day (so no look-ahead; Asian markets are therefore one session stale). The gate then blocks a trade when the backdrop opposes it:
variant G4 = block when |score|>=4 against the trade (what the live gate does), G2 = block at |score|>=2. Filtering is applied after the fact, so a blocked trade
does not free a later same-day entry (small bias). Usage: python scripts/options_gate_replay.py [INDEX ...]"""
from __future__ import annotations
import json, os, sys
from collections import defaultdict
from datetime import time
sys.path.insert(0, os.getcwd()); sys.path.insert(0, os.path.join(os.getcwd(), "scripts"))
import pandas as pd
import options_replay as R
from app.options.paper import SPECS, direction
from app.review import hand_review as hr
from app.desk import globalcues as gc
from app.market_data.providers import YahooData
from app.market_data.yahoo_live import YahooLive

def trades_for(names):
    md = YahooData(YahooLive()); vix = md.index_candles("INDIA VIX", "5m", 59)["close"]; out = []
    for name in names:
        sp = SPECS[name]; df = md.index_candles(sp["index"], "5m", 59)
        dd = md.index_candles(sp["index"], "1d", 400)[["open", "high", "low", "close"]].dropna()
        for day in sorted(set(df.index.date)):
            d5 = df[df.index.date == day]
            if len(d5) < 30: continue
            prior = dd[dd.index.date < day]; watch = {"dir": None, "n": 0}; pos = None
            for i in range(len(d5)):
                ts = d5.index[i]
                if ts.time() >= time(15, 10) or i == len(d5) - 1:
                    if pos: R._close(pos, d5, i, vix, sp, "square-off", out); pos = None
                    break
                if pos and R._manage(pos, d5, i, vix, sp, out): pos = None
                if pos or not (time(9, 45) <= ts.time() < time(14, 0)): continue
                hist = df[df.index <= ts]
                try: r = direction(hist)
                except Exception: continue
                watch = {"dir": r["dir"], "n": (watch["n"] + 1 if r["dir"] == watch["dir"] else 1)} if r["dir"] else {"dir": None, "n": 0}
                if not r["dir"] or watch["n"] < R.OBS: continue
                try: rv = hr.analyse(hist, r["dir"], prior, None, name)
                except Exception: continue
                if rv["verdict"] == "GO": pos = R._open(name, sp, r["dir"], d5, i, vix)
        print(f"  {name} done", flush=True)
    return out

def global_by_day(days):
    import yfinance as yf
    hist = {}
    for name, tk, grp in gc.TICKERS:
        try: hist[tk] = (name, grp, yf.Ticker(tk).history(period="120d")["Close"].dropna())
        except Exception: pass
    res = {}
    for d in days:
        rows = []
        for tk, (name, grp, h) in hist.items():
            h2 = h[[str(x)[:10] < d for x in h.index]]
            if len(h2) >= 2: rows.append({"name": name, "group": grp, "chg_pct": (float(h2.iloc[-1]) / float(h2.iloc[-2]) - 1) * 100})
        res[d] = gc.score(rows) if len(rows) >= 5 else None
    return res

def stat(tr):
    if not tr: return {"n": 0}
    net = [t["net"] for t in tr]; w = [x for x in net if x > 0]; l = [x for x in net if x <= 0]; by = defaultdict(float)
    for t in tr: by[t["day"]] += t["net"]
    cum = peak = dd = 0.0
    for d in sorted(by): cum += by[d]; peak = max(peak, cum); dd = min(dd, cum - peak)
    return {"n": len(tr), "win": round(100 * len(w) / len(tr)), "pf": round(sum(w) / abs(sum(l)), 2) if l and sum(l) else None, "net": round(sum(net)), "avg_day": round(sum(by.values()) / len(by)), "worst_day": round(min(by.values())), "max_dd": round(dd)}

if __name__ == "__main__":
    names = sys.argv[1:] or ["NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY"]
    tr = trades_for(names); gb = global_by_day(sorted({t["day"] for t in tr}))
    def blocked(t, thr):
        g = gb.get(t["day"]); 
        if not g: return False
        return (t["dir"] == "DOWN" and g["score"] >= thr) or (t["dir"] == "UP" and g["score"] <= -thr)
    rep = {"no_global_gate": stat(tr), "G4_block_at_4": stat([t for t in tr if not blocked(t, 4)]), "G2_block_at_2": stat([t for t in tr if not blocked(t, 2)]),
           "blocked_by_G4": stat([t for t in tr if blocked(t, 4)]), "blocked_by_G2": stat([t for t in tr if blocked(t, 2)])}
    json.dump({"report": rep, "global": gb, "trades": tr}, open("../research/reports/options_gate_replay.json", "w"), default=str)
    for k, v in rep.items(): print(k, json.dumps(v))

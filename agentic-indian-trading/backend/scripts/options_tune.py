"""Tune the hand review's 'Room to run' and 'Reward : risk' fail thresholds against the replay. Same engine path as options_replay (direction held 2 scans -> review
-> premium stop/target); only the thresholds change. Prints each setting with a first-half / second-half split so a fluke is visible.
Usage: python scripts/options_tune.py [INDEX ...]"""
from __future__ import annotations
import json, os, sys
from collections import defaultdict
from datetime import time
sys.path.insert(0, os.getcwd())
import pandas as pd
sys.path.insert(0, os.path.join(os.getcwd(), "scripts"))
import options_replay as R
from app.options.paper import SPECS, direction
from app.review import hand_review as hr
from app.market_data.providers import YahooData
from app.market_data.yahoo_live import YahooLive

SETTINGS = {"S0_current (room .8, rr 1.0)": (0.8, 1.0), "S1_room .5": (0.5, 1.0), "S2_rr .8": (0.8, 0.8), "S3_room .5 rr .8": (0.5, 0.8), "S4_room .3 rr .6": (0.3, 0.6)}

def main(names):
    md = YahooData(YahooLive())
    vix = md.index_candles("INDIA VIX", "5m", 59)["close"]
    res = {k: [] for k in SETTINGS}
    for name in names:
        sp = SPECS[name]
        df = md.index_candles(sp["index"], "5m", 59)
        dd = md.index_candles(sp["index"], "1d", 400)[["open", "high", "low", "close"]].dropna()
        for day in sorted(set(df.index.date)):
            d5 = df[df.index.date == day]
            if len(d5) < 30: continue
            prior = dd[dd.index.date < day]
            watch = {"dir": None, "n": 0}; open_ = {k: None for k in SETTINGS}
            for i in range(len(d5)):
                ts = d5.index[i]
                if ts.time() >= time(15, 10) or i == len(d5) - 1:
                    for k, p in open_.items():
                        if p: R._close(p, d5, i, vix, sp, "square-off", res[k]); open_[k] = None
                    break
                for k, p in list(open_.items()):
                    if p and R._manage(p, d5, i, vix, sp, res[k]): open_[k] = None
                if not (time(9, 45) <= ts.time() < time(14, 0)): continue
                hist = df[df.index <= ts]
                try: r = direction(hist)
                except Exception: continue
                watch = {"dir": r["dir"], "n": (watch["n"] + 1 if r["dir"] == watch["dir"] else 1)} if r["dir"] else {"dir": None, "n": 0}
                if not r["dir"] or watch["n"] < R.OBS: continue
                for k, (rf, qf) in SETTINGS.items():
                    if open_[k]: continue
                    hr.ROOM_FAIL, hr.RR_FAIL = rf, qf
                    try: rv = hr.analyse(hist, r["dir"], prior, None, name)
                    except Exception: continue
                    if rv["verdict"] == "GO": open_[k] = R._open(name, sp, r["dir"], d5, i, vix)
        print(f"  {name} done", flush=True)
    hr.ROOM_FAIL, hr.RR_FAIL = 0.8, 1.0
    out = {}
    for k, tr in res.items():
        days = sorted({t["day"] for t in tr}); mid = days[len(days) // 2] if days else ""
        def stat(sub):
            if not sub: return {"n": 0}
            net = [t["net"] for t in sub]; w = [x for x in net if x > 0]; l = [x for x in net if x <= 0]
            by = defaultdict(float)
            for t in sub: by[t["day"]] += t["net"]
            cum = peak = dd_ = 0.0
            for d in sorted(by): cum += by[d]; peak = max(peak, cum); dd_ = min(dd_, cum - peak)
            return {"n": len(sub), "days": len(by), "win": round(100 * len(w) / len(sub)), "pf": round(sum(w) / abs(sum(l)), 2) if l and sum(l) else None,
                    "net": round(sum(net)), "avg_day": round(sum(by.values()) / len(by)), "worst_day": round(min(by.values())), "max_dd": round(dd_)}
        out[k] = {"all": stat(tr), "first_half": stat([t for t in tr if t["day"] < mid]), "second_half": stat([t for t in tr if t["day"] >= mid])}
    json.dump({"indices": names, "result": out, "trades": res}, open("../research/reports/options_tune.json", "w"), default=str)
    for k, v in out.items(): print(k, json.dumps(v))

if __name__ == "__main__":
    main(sys.argv[1:] or ["NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY"])

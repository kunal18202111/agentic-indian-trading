"""Historical replay of the option signal chain: direction() (5/10/15m alignment held 2 scans) -> hand review -> premium stop/target.
Measures whether each gate adds edge. LIMITS (printed in the report): premiums are Black-Scholes at India VIX x per-index IV multiplier (no real
skew/IV change), fills are mid +/- the modelled spread, stop/target are checked on 5m closes, ~59 trading days of Yahoo 5m data only.
Usage: python scripts/options_replay.py [INDEX ...]   (default: all enabled indices)"""
from __future__ import annotations
import json, os, sys, time as _t
from datetime import date, datetime, time
from collections import defaultdict
sys.path.insert(0, os.getcwd())
import pandas as pd
from app.market_data.providers import YahooData
from app.market_data.yahoo_live import YahooLive
from app.options.paper import SPECS, direction, alignment, bs_price, next_expiry, t_years, charges, IST
from app.review import hand_review as hr

STOP, TARGET, HS_PCT, MIN_HS, OBS = 0.25, 0.50, 0.6, 0.30, 2
VARIANTS = ("A_direction_only", "B_review_GO_strict", "C_review_GO_or_softGO", "D_intrabar_direction_only", "E_intrabar_review_GO_or_softGO")

def fill(mid, side):
    hs = max(MIN_HS, mid * HS_PCT / 100)
    return round(mid + hs if side == "BUY" else max(mid - hs, 0.05), 2)

def run(names):
    md = YahooData(YahooLive())
    vix = md.index_candles("INDIA VIX", "5m", 59)["close"]
    res = {v: [] for v in VARIANTS}
    for name in names:
        sp = SPECS[name]
        df = md.index_candles(sp["index"], "5m", 59)
        dd = md.index_candles(sp["index"], "1d", 400)[["open", "high", "low", "close"]].dropna()
        days = sorted(set(df.index.date))
        t0 = _t.time()
        for day in days:
            d5 = df[df.index.date == day]
            if len(d5) < 30: continue
            prior = dd[dd.index.date < day]
            watch = {"dir": None, "n": 0}
            open_ = {v: None for v in VARIANTS}
            for i in range(len(d5)):
                ts = d5.index[i]
                if ts.time() >= time(15, 10) or i == len(d5) - 1:
                    for v, p in open_.items():          # square-off
                        if p: _close(p, d5, i, vix, sp, "square-off", res[v]); open_[v] = None
                    break
                # manage open positions on this bar's close
                for v, p in list(open_.items()):
                    if p and _manage(p, d5, i, vix, sp, res[v]): open_[v] = None
                if not (time(9, 45) <= ts.time() < time(14, 0)): continue
                # ---- forming-candle variants: alignment from COMPLETED bars, entry the moment price crosses the prior 30-min extreme inside this bar
                done = df[df.index < ts]
                try: al = alignment(done)
                except Exception: al = {"dir": None}
                if al["dir"]:
                    o, hi_, lo_ = float(d5["open"].iloc[i]), float(d5["high"].iloc[i]), float(d5["low"].iloc[i])
                    if al["dir"] == "UP" and hi_ > al["level"]: px = max(o, al["level"])
                    elif al["dir"] == "DOWN" and lo_ < al["level"]: px = min(o, al["level"])
                    else: px = None
                    if px is not None:
                        rvi = None
                        for v in ("D_intrabar_direction_only", "E_intrabar_review_GO_or_softGO"):
                            if open_[v]: continue
                            if v.startswith("E"):
                                if rvi is None:
                                    part = d5.iloc[i:i + 1].copy()
                                    part["open"], part["high"], part["low"], part["close"] = o, max(o, px), min(o, px), px
                                    part["volume"] = float(done["volume"].iloc[-6:].median()) * 0.5
                                    try: rvi = hr.analyse(pd.concat([done, part]), al["dir"], prior, None, name)
                                    except Exception: rvi = {"verdict": "NO"}
                                if rvi["verdict"] != "GO": continue
                            open_[v] = _open(name, sp, al["dir"], d5, i, vix, spot=px)
                            if _manage(open_[v], d5, i, vix, sp, res[v]): open_[v] = None      # the entry bar's own close can already stop it out
                hist = df[df.index <= ts]
                try: r = direction(hist)
                except Exception: continue
                watch = {"dir": r["dir"], "n": (watch["n"] + 1 if r["dir"] and r["dir"] == watch["dir"] else (1 if r["dir"] else 0))} if r["dir"] else {"dir": None, "n": 0}
                if not r["dir"] or watch["n"] < OBS: continue
                rv = None
                for v in VARIANTS[:3]:
                    if open_[v]: continue
                    if v != "A_direction_only":
                        if rv is None:
                            try: rv = hr.analyse(hist, r["dir"], prior, None, name)
                            except Exception: rv = {"verdict": "NO"}
                        ok = rv["verdict"] == "GO" and (v == "C_review_GO_or_softGO" or not rv.get("soft"))
                        if not ok: continue
                    open_[v] = _open(name, sp, r["dir"], d5, i, vix)
        print(f"  {name}: done in {_t.time() - t0:.0f}s", flush=True)
    return res

def _vix_at(vix, ts):
    s = vix[vix.index <= ts]
    return float(s.iloc[-1]) if len(s) else 14.0

def _prem(p, spot, ts, vix, sp):
    return bs_price(p["kind"], spot, p["strike"], t_years(ts, p["expiry"]), _vix_at(vix, ts) / 100 * sp["iv_mult"])

def _open(name, sp, d, d5, i, vix, spot=None):
    ts = d5.index[i]; intra = spot is not None
    spot = float(d5["close"].iloc[i]) if spot is None else float(spot)
    kind = "CE" if d == "UP" else "PE"
    k = round(spot / sp["step"]) * sp["step"]
    exp = next_expiry(ts.date(), sp["expiry_weekday"], sp["weekly"])
    p = {"name": name, "kind": kind, "strike": k, "expiry": exp, "entry_ts": ts, "dir": d, "intra": intra}
    mid = _prem(p, spot, ts, vix, sp); f = fill(mid, "BUY")
    p.update(entry=f, stop=f * (1 - STOP), target=f * (1 + TARGET), lot=sp["lot"], bad=f < 1.0)
    return p

def _manage(p, d5, i, vix, sp, out):
    loc = d5.index.get_loc(p["entry_ts"])
    if i < loc or (i == loc and not p.get("intra")): return False
    ts = d5.index[i]; spot = float(d5["close"].iloc[i])
    ex = fill(_prem(p, spot, ts, vix, sp), "SELL")
    if ex <= p["stop"]: _fin(p, ex, ts, "stop", out); return True
    if ex >= p["target"]: _fin(p, ex, ts, "target", out); return True
    return False

def _close(p, d5, i, vix, sp, why, out):
    ts = d5.index[i]; ex = fill(_prem(p, float(d5["close"].iloc[i]), ts, vix, sp), "SELL"); _fin(p, ex, ts, why, out)

def _fin(p, ex, ts, why, out):
    if p["bad"]: return
    q = p["lot"]
    net = (ex - p["entry"]) * q - charges(p["entry"], q, "BUY") - charges(ex, q, "SELL")
    out.append({"name": p["name"], "day": str(p["entry_ts"].date()), "dir": p["dir"], "net": round(net, 2), "why": why, "risk": round((p["entry"] - p["stop"]) * q, 2)})

def _side(tr, d):
    s = [t["net"] for t in tr if t["dir"] == d]
    return {"n": len(s), "net": round(sum(s)), "win_pct": round(100 * sum(1 for x in s if x > 0) / len(s), 1) if s else 0}

def report(res):
    out = {}
    for v, tr in res.items():
        if not tr: out[v] = {"trades": 0}; continue
        net = [t["net"] for t in tr]; w = [x for x in net if x > 0]; l = [x for x in net if x <= 0]
        byday = defaultdict(float)
        for t in tr: byday[t["day"]] += t["net"]
        days = sorted(byday); neg = sum(1 for d in days if byday[d] < 0)
        out[v] = {"trades": len(tr), "days_traded": len(days), "win_pct": round(100 * len(w) / len(tr), 1), "net_rs_1lot": round(sum(net)), "avg_trade": round(sum(net) / len(tr)),
                  "profit_factor": round(sum(w) / abs(sum(l)), 2) if l and sum(l) else None, "avg_win": round(sum(w) / len(w)) if w else 0, "avg_loss": round(sum(l) / len(l)) if l else 0,
                  "avg_day": round(sum(byday.values()) / len(days)), "losing_days": neg, "worst_day": round(min(byday.values())), "best_day": round(max(byday.values())),
                  "UP": _side(tr, "UP"), "DOWN": _side(tr, "DOWN"), "by_index": {n: {"n": sum(1 for t in tr if t["name"] == n), "net": round(sum(t["net"] for t in tr if t["name"] == n))} for n in sorted({t["name"] for t in tr})},
                  "exits": {k: sum(1 for t in tr if t["why"] == k) for k in ("target", "stop", "square-off")}}
    return out

if __name__ == "__main__":
    names = sys.argv[1:] or list(SPECS)
    res = run(names)
    rep = report(res)
    json.dump({"indices": names, "report": rep, "trades": res}, open("../research/reports/options_replay.json", "w"), default=str)
    for v, r in rep.items(): print(v, json.dumps(r))

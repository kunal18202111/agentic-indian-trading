"""200-trade walk-forward test with loss post-mortems.

modes:  fetch | control | learn | random | report
  control : pooled ensemble of 7 long setups, no learning
  learn   : same ensemble; after EVERY closed trade the learner updates (losses get a post-mortem, buckets with negative
            shrunk expectancy get blocked, a symbol that just lost is benched for the day). Lessons only affect LATER
            entries (the engine calls on_close before any later bar is processed), so there is no look-ahead.
  random  : random entries with the same stop structure/exits/costs (does anything beat chance?)
Same data, costs, slippage, risk engine for all three. Takes the FIRST 200 closed trades chronologically.
Simulation on ~59 days of 5m feed data with today's liquid names: results are optimistic upper bounds."""
import json, pickle, sys, pathlib
from collections import defaultdict
import numpy as np, pandas as pd

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend")); sys.path.insert(0, str(ROOT / "scripts"))
import os
OUT = ROOT / "research" / "reports" / "learn200"; OUT.mkdir(parents=True, exist_ok=True)
DATA = os.environ.get("DATA", "data.pkl")
N = 200


def load_cfg():
    from app.config import Settings
    from app.database.audit import AuditLog
    from app.database.config_service import ConfigService
    from app.database.session import Database
    s = Settings(); db = Database(s.database_url); db.create_all()
    cfg = ConfigService(db, AuditLog(db)).config
    return cfg.model_copy(update={"max_positions": 4})         # more concurrent slots so 200 trades fit in 59 days


def fetch():
    from app.market_data.factory import make_md
    md = make_md()
    files = ["universe.txt"] + (["universe_wide_extra.txt"] if os.environ.get("WIDE") else [])
    syms = list(dict.fromkeys(l.strip() for f in files for l in open(ROOT / "universe" / f) if l.strip() and not l.startswith("#")))
    frames, skipped = {}, []
    for s in syms:
        try: frames[s] = md.candles(s, "5m", 59)
        except Exception as e: skipped.append(s)
    idx = md.index_candles("NIFTY 50", "5m", 59)
    pickle.dump((frames, idx), open(OUT / DATA, "wb"))
    print(f"fetched {len(frames)} symbols, skipped {skipped}")


def bucket(v, edges, labels):
    for e, l in zip(edges, labels):
        if v < e: return l
    return labels[-1]


class Learner:
    MIN_N, SHRINK, BLOCK_BELOW, EXPLORE = 25, 4, -0.30, 0.20   # block a bucket after 25+ trades when shrunk avg R < -0.30; 20% of blocked signals still taken so rules can recover

    def __init__(self, learn: bool):
        self.learn = learn
        self.stats = defaultdict(lambda: [0, 0, 0.0])   # key -> [n, wins, sumR]
        self.benched = {}                               # symbol -> date it lost (no re-entry same day)
        self.feat = {}                                  # symbol -> features of its latest signal
        self.log = []                                   # post-mortems
        self.rules_added = []                           # (trade_no, rule)
        self.blocked_signals = 0
        self.n_closed = 0
        self.rng = np.random.default_rng(11)

    def keys(self, f):
        return [f"setup={f['setup']}", f"hour={f['hour']}", f"rvol={f['rvol']}", f"rsi={f['rsi']}", f"adx={f['adx']}",
                f"stop%={f['stopb']}", f"regime={f['regime']}", f"sector={f['sector']}", f"setup×hour={f['setup']}|{f['hour']}"]

    def est(self, k):
        n, _, sr = self.stats[k]
        return sr / (n + self.SHRINK), n

    def blocked_by(self, f, sym, day):
        if not self.learn: return None
        if self.benched.get(sym) == day: return "benched today after a loss"
        for k in self.keys(f):
            e, n = self.est(k)
            if n >= self.MIN_N and e < self.BLOCK_BELOW: return f"{k} (n={n}, shrunk avgR={e:+.2f})"
        return None

    def on_close(self, t):
        self.n_closed += 1
        f = self.feat.get(t["symbol"])
        if not f: return
        risk = t["qty"] * (f["entry"] - f["stop"])
        R = t["net"] / risk if risk > 0 else 0.0
        held = (pd.Timestamp(t["exit_ts"]) - pd.Timestamp(t["entry_ts"])).total_seconds() / 300
        t["R"], t["setup"], t["hour"], t["rvol_b"], t["rsi_b"], t["regime"], t["bars_held"] = R, f["setup"], f["hour"], f["rvol"], f["rsi"], f["regime"], held
        pre = {k: self.est(k) for k in self.keys(f)}
        for k in self.keys(f):
            s = self.stats[k]; s[0] += 1; s[1] += t["net"] > 0; s[2] += R
        if t["net"] <= 0:
            causes = []
            if str(t["reason"]).startswith("stop") and held <= 3: causes.append("stopped out within 15 min (entry timing / stop too tight)")
            if f["hour"] in ("13:30-14:30",): causes.append("late-session entry, little time/momentum left")
            if f["rvol"] == "<1.3": causes.append("thin volume confirmation")
            if f["rsi"] == ">70": causes.append("bought an extended move (RSI>70)")
            if f["regime"] == "SIDEWAYS": causes.append("choppy/sideways market")
            if f["stopb"] == "<0.5%": causes.append("very tight stop, easily noise-tagged")
            if not causes: causes.append("clean stop-out: setup simply failed")
            new_rules = []
            if self.learn:
                self.benched[t["symbol"]] = pd.Timestamp(t["entry_ts"]).date()
                for k in self.keys(f):
                    e, n = self.est(k)
                    if n >= self.MIN_N and e < self.BLOCK_BELOW and not (pre[k][1] >= self.MIN_N and pre[k][0] < self.BLOCK_BELOW):
                        new_rules.append(k); self.rules_added.append((self.n_closed, k))
            self.log.append({"trade_no": self.n_closed, "symbol": t["symbol"], "setup": f["setup"], "entry_ts": str(t["entry_ts"]),
                             "net": round(t["net"], 2), "R": round(R, 2), "exit": t["reason"], "causes": causes,
                             "lesson_applied": ["bench symbol for the rest of the day"] + [f"BLOCK {k}" for k in new_rules] if self.learn else []})


def make_ensemble(L: Learner, cfg):
    from app.strategies.base import Strategy
    from app.strategies.library import default_strategies
    from research_indicators import RSI2Pullback, BollingerBounce, SupertrendFlip, OR30Breakout
    from app.market_data.sectors import sector_of
    parts = list(default_strategies().values()) + [RSI2Pullback(), BollingerBounce(), SupertrendFlip(), OR30Breakout()]

    class Ensemble(Strategy):
        name = "ensemble"; min_bars = 20
        def window(self, c): return c.t("first_entry_after"), c.t("no_new_entries_after")
        def evaluate(self, symbol, df, ctx, c):
            for p in parts:
                sg = p.evaluate(symbol, df, ctx, c)
                if not sg: continue
                b = df.iloc[-1]; t = df.index[-1]
                f = {"setup": p.name, "entry": sg.entry, "stop": sg.stop,
                     "hour": bucket(t.hour * 60 + t.minute, [10 * 60 + 30, 12 * 60, 13 * 60 + 30], ["09:30-10:30", "10:30-12:00", "12:00-13:30", "13:30-14:30"]),
                     "rvol": bucket(float(b["rvol"] or 0), [1.3, 2.0], ["<1.3", "1.3-2", ">2"]),
                     "rsi": bucket(float(b["rsi"]), [45, 60, 70], ["<45", "45-60", "60-70", ">70"]),
                     "adx": bucket(float(b["adx"]), [20, 30], ["<20", "20-30", ">30"]),
                     "stopb": bucket((sg.entry - sg.stop) / sg.entry * 100, [0.5, 1.0], ["<0.5%", "0.5-1%", ">1%"]),
                     "regime": ctx.regime, "sector": sector_of(symbol)}
                why = L.blocked_by(f, symbol, t.date())
                if why and L.rng.random() > L.EXPLORE: L.blocked_signals += 1; continue
                L.feat[symbol] = f
                sg.reasons = [f"setup={p.name}"] + list(sg.reasons)
                return sg
            return None
    return Ensemble()


def summarize(trades: pd.DataFrame):
    t = trades.head(N); net = t["net"].values
    w, l = net[net > 0], net[net <= 0]
    rng = np.random.default_rng(0)
    boots = [rng.choice(net, len(net)).mean() for _ in range(5000)] if len(net) else [0]
    p = len(w) / max(len(net), 1)
    return {"trades": len(net), "wins": int(len(w)), "losses": int(len(l)), "win_rate_pct": round(p * 100, 1),
            "win_rate_95ci": [round((p - 1.96 * (p * (1 - p) / max(len(net), 1)) ** .5) * 100, 1), round((p + 1.96 * (p * (1 - p) / max(len(net), 1)) ** .5) * 100, 1)],
            "net_pnl": round(float(net.sum()), 2), "return_pct_on_capital": round(float(net.sum()) / 500, 2),
            "profit_factor": round(float(w.sum() / -l.sum()), 2) if l.sum() < 0 else None,
            "expectancy_per_trade": round(float(net.mean()), 2), "expectancy_95ci": [round(float(np.percentile(boots, 2.5)), 2), round(float(np.percentile(boots, 97.5)), 2)],
            "avg_win": round(float(w.mean()), 2) if len(w) else 0, "avg_loss": round(float(l.mean()), 2) if len(l) else 0,
            "charges": round(float(t["charges"].sum()), 2),
            "by_50": [{"trades": f"{i + 1}-{i + 50}", "win_rate": round(float((c["net"] > 0).mean() * 100), 1), "net": round(float(c["net"].sum()), 2)}
                      for i in range(0, len(t), 50) for c in [t.iloc[i:i + 50]]],
            "span": [str(t["entry_ts"].iloc[0]), str(t["exit_ts"].iloc[-1])] if len(t) else None}


def run(mode):
    from app.backtesting.engine import Backtester, RandomEntry
    frames, idx = pickle.load(open(OUT / DATA, "rb")); cfg = load_cfg()
    import os
    variant = os.environ.get("EXIT", "base"); tag = mode + ("" if variant == "base" else "_" + variant) + os.environ.get("SUFFIX", "")
    if variant != "base":
        import app.backtesting.engine as E
        orig = E.evaluate_exit
        def patched(pos, price, now, cfg_, bar=None):
            d = orig(pos, price, now, cfg_, bar)
            if d.exit and d.reason == "momentum-reversal":
                if variant == "noreversal" or (now.replace(tzinfo=None) - pd.Timestamp(pos.entry_ts).tz_localize(None)).total_seconds() < 1800:
                    return type(d)(False, "", None)
            return d
        E.evaluate_exit = patched
    if os.environ.get("MINSTOP"):
        import app.strategies.base as B
        B.MIN_STOP_PCT = float(os.environ["MINSTOP"])
    if os.environ.get("RRMIN"):
        import app.strategies.base as B2
        _ob, _rr = B2.Strategy._build, float(os.environ["RRMIN"])
        B2.Strategy._build = lambda self, symbol, df, stop, reasons, rr=2.0: _ob(self, symbol, df, stop, reasons, max(rr, _rr))
    L = Learner(learn=(mode == "learn"))
    if mode == "random":
        # stop distances drawn from the real ensemble's typical 0.4-1.2% range
        st = [RandomEntry(prob=0.010, seed=7, stop_pcts=[0.5, 0.7, 0.9, 1.1])]
        r = Backtester(cfg).run(frames, st, idx)
    else:
        r = Backtester(cfg).run(frames, [make_ensemble(L, cfg)], idx, on_close=L.on_close)
    tr = r.trades.sort_values("exit_ts").reset_index(drop=True)
    if "R" not in tr.columns and L.n_closed:                     # attach per-trade features recorded in on_close order
        pass
    tr.to_csv(OUT / f"{tag}_trades.csv", index=False)
    res = {"mode": mode, "summary": summarize(tr), "total_trades_available": len(tr), "blocked_signals": L.blocked_signals,
           "rules_learned": L.rules_added, "loss_postmortems": L.log}
    json.dump(res, open(OUT / f"{tag}.json", "w"), indent=1, default=str)
    print(tag, json.dumps(res["summary"], default=str))


def report():
    for m in ("control", "learn", "random"):
        p = OUT / f"{m}.json"
        if not p.exists(): print(m, "not finished"); continue
        r = json.load(open(p)); s = r["summary"]
        print(f"\n== {m.upper()} ==  first {s['trades']} of {r['total_trades_available']} trades")
        print(f"win rate {s['win_rate_pct']}% (95% CI {s['win_rate_95ci']}) | {s['wins']}W/{s['losses']}L | net Rs {s['net_pnl']} ({s['return_pct_on_capital']}% of capital) | PF {s['profit_factor']}")
        print(f"expectancy Rs {s['expectancy_per_trade']}/trade (95% CI {s['expectancy_95ci']}) | avg win {s['avg_win']} avg loss {s['avg_loss']} | charges {s['charges']}")
        for b in s["by_50"]: print("   ", b)
        if m == "learn":
            print(f"signals blocked by learned rules: {r['blocked_signals']}; rules learned: {len(r['rules_learned'])}")
            for n, k in r["rules_learned"][:15]: print(f"   after trade #{n}: BLOCK {k}")


if __name__ == "__main__":
    {"fetch": fetch, "report": report}.get(sys.argv[1], lambda: run(sys.argv[1]))()

"""Research: compare well-known long-only intraday setups in the SAME cost-aware backtest harness (real NSE 5m data,
~59 days, risk engine + costs + slippage shared with live). Evidence only; a pass here is still not a promise."""
import json, sys, pathlib
from datetime import time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))
import pandas as pd
from app.backtesting.validation import validate
from app.config import Settings
from app.database.audit import AuditLog
from app.database.config_service import ConfigService
from app.database.session import Database
from app.market_data.factory import make_md
from app.strategies.base import Strategy


class RSI2Pullback(Strategy):
    """Connors-style: in an up-trend (close>EMA50, EMA20>EMA50) buy a sharp short-term oversold dip (RSI(2)<10)."""
    name = "rsi2_dip"
    def window(self, cfg): return time(9, 45), time(14, 0)
    def evaluate(self, symbol, df, ctx, cfg):
        bar = self._ready(df, ctx, cfg)
        if bar is None: return None
        c = df["close"]; d = c.diff(); up = d.clip(lower=0).ewm(alpha=0.5, adjust=False).mean(); dn = (-d.clip(upper=0)).ewm(alpha=0.5, adjust=False).mean()
        rsi2 = 100 - 100 / (1 + up / dn.replace(0, 1e-9))
        if not (bar["close"] > bar["ema50"] and bar["ema20"] > bar["ema50"] and rsi2.iloc[-1] < 10 and bar["close"] > bar["vwap"] * 0.995): return None
        return self._build(symbol, df, float(bar["close"]) - 1.5 * float(bar["atr"]), ["RSI(2) dip in up-trend"], rr=1.5)


class BollingerBounce(Strategy):
    """Up-trend, price tags the lower Bollinger band and closes back above it on a green bar. Target: middle band."""
    name = "bb_bounce"
    def window(self, cfg): return time(9, 45), time(14, 0)
    def evaluate(self, symbol, df, ctx, cfg):
        bar = self._ready(df, ctx, cfg)
        if bar is None or len(df) < 3: return None
        prev = df.iloc[-2]
        if not (bar["ema20"] > bar["ema50"] and prev["low"] <= prev["bb_lo"] and bar["close"] > bar["bb_lo"] and bar["close"] > bar["open"]): return None
        sig = self._build(symbol, df, float(min(bar["low"], prev["low"])) - 0.1 * float(bar["atr"]), ["bounce off lower Bollinger band"], rr=1.5)
        return sig


class SupertrendFlip(Strategy):
    """Supertrend flips up while above VWAP with ADX>=20 and volume support. Stop = supertrend line."""
    name = "supertrend_flip"
    def window(self, cfg): return time(9, 45), time(14, 0)
    def evaluate(self, symbol, df, ctx, cfg):
        bar = self._ready(df, ctx, cfg)
        if bar is None or len(df) < 3: return None
        if not (df["st_dir"].iloc[-1] == 1 and df["st_dir"].iloc[-2] == -1 and bar["close"] > bar["vwap"] and bar["adx"] >= 20 and bar["rvol"] >= 1.0): return None
        return self._build(symbol, df, float(bar["st_line"]), ["supertrend flipped up above VWAP"], rr=2.0)


class OR30Breakout(Strategy):
    """Wider 30-minute opening range (6 bars) breakout with volume; stop at range midpoint (not the low) to keep stops sane."""
    name = "orb30"
    def window(self, cfg): return time(9, 45), time(11, 30)
    def evaluate(self, symbol, df, ctx, cfg):
        bar = self._ready(df, ctx, cfg)
        if bar is None: return None
        today = df[df.index.date == df.index[-1].date()]
        o = today[today.index.time < time(9, 45)]
        if len(o) < 6: return None
        hi, lo = float(o["high"].max()), float(o["low"].min())
        after = today[today.index.time >= time(9, 45)]
        cr = after[after["close"] > hi]
        if cr.empty or cr.index[0] != df.index[-1] or not (bar["rvol"] >= 1.2 and bar["close"] > bar["vwap"]): return None
        return self._build(symbol, df, (hi + lo) / 2, ["30-min range breakout"], rr=2.0)


def main():
    s = Settings(); db = Database(s.database_url); db.create_all()
    cfg = ConfigService(db, AuditLog(db)).config
    md = make_md(); frames = {}
    syms = cfg.watchlist
    if "--universe" in sys.argv:
        syms = [l.strip() for l in open(pathlib.Path(__file__).resolve().parents[1] / "universe" / "universe.txt") if l.strip() and not l.startswith("#")]
    print(f"testing on {len(syms)} symbols", flush=True)
    for sym in syms:
        try: frames[sym] = md.candles(sym, "5m", 59)
        except Exception: pass
    idx = md.index_candles("NIFTY 50", "5m", 59)
    out = {}
    from app.strategies.library import default_strategies
    extra = list(default_strategies().values()) if "--universe" in sys.argv else []
    for st in (*extra, RSI2Pullback(), BollingerBounce(), SupertrendFlip(), OR30Breakout()):
        r = validate(st, frames, idx, cfg); m = r["overall"]
        out[st.name] = {"passed": r["passed"], **{k: m[k] for k in ("trades", "net_pnl", "win_rate", "profit_factor", "expectancy", "max_drawdown_pct")},
                        "random_baseline_net": r.get("random_baseline", {}).get("net_pnl") if isinstance(r.get("random_baseline"), dict) else r.get("random_baseline")}
        print(st.name, out[st.name], flush=True)
    json.dump(out, open("research/reports/" + ("universe_research.json" if "--universe" in sys.argv else "indicator_research.json"), "w"), indent=1, default=str)

if __name__ == "__main__":
    main()

"""Full-universe scan (all symbols in ../universe.txt). Ranks by a transparent score; places NO trades.
Daily: trend (close > EMA50 > EMA200), 20-day relative strength vs NIFTY, ATR% (must be big enough to beat costs).
Intraday (5m, completed bars only): above VWAP, relative volume, ADX, RSI not stretched, not already extended."""
import sys, pathlib, io, contextlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "backend"))
import pandas as pd
from app.strategies import indicators as ind
from app.market_data.factory import make_md

root = pathlib.Path(__file__).resolve().parents[1] / "universe"
syms = [l.strip() for l in open(root / "universe.txt") if l.strip() and not l.startswith("#")]
md = make_md()
def _daily(df):
    return df.rename(columns=str.capitalize).dropna()


nd = _daily(md.index_candles("NIFTY 50", "1d", 250))
nret20 = float(nd["Close"].iloc[-1] / nd["Close"].iloc[-21] - 1) * 100
rows, skipped = [], []
for s in syms:
    try:
        d = _daily(md.candles(s, "1d", 300))
        if len(d) < 200: raise ValueError("short history")
        c = d["Close"]; e50, e200 = ind.ema(c, 50).iloc[-1], ind.ema(c, 200).iloc[-1]
        atrp = float(ind.atr(d.rename(columns=str.lower)).iloc[-1] / c.iloc[-1] * 100)
        rs20 = float(c.iloc[-1] / c.iloc[-21] - 1) * 100 - nret20
        turnover_cr = float((d["Close"] * d["Volume"]).tail(20).mean() / 1e7)
        i = ind.add_all(md.candles(s, "5m", 5)); b = i.iloc[-1]
        today = i[i.index.date == i.index[-1].date()]
        chg = float(b["close"] / today["open"].iloc[0] - 1) * 100
        sc, why = 0, []
        if c.iloc[-1] > e50 > e200: sc += 2; why.append("daily up-trend")
        elif c.iloc[-1] < e50: sc -= 2; why.append("daily below EMA50")
        if rs20 > 0: sc += 1; why.append(f"beats NIFTY by {rs20:.1f}% (20d)")
        else: sc -= 1
        if b["close"] > b["vwap"]: sc += 1; why.append("above VWAP")
        else: sc -= 1
        if b["rvol"] >= 1.3: sc += 1; why.append(f"volume {b['rvol']:.1f}x")
        if b["adx"] >= 20 and b["ema9"] > b["ema20"]: sc += 1; why.append(f"trend strength ADX {b['adx']:.0f}")
        if b["rsi"] > 72: sc -= 2; why.append(f"overbought RSI {b['rsi']:.0f}")
        if chg > 2.5: sc -= 1; why.append(f"already +{chg:.1f}% today")
        if atrp < 1.0: sc -= 2; why.append(f"range too small ({atrp:.1f}%/day) vs costs")
        if turnover_cr < 100: sc -= 2; why.append("thin liquidity")
        rows.append(dict(sym=s, px=round(float(b["close"]), 2), score=sc, chg=round(chg, 2), rsi=round(float(b["rsi"]), 0), rvol=round(float(b["rvol"]), 1),
                         atrp=round(atrp, 1), rs20=round(rs20, 1), why="; ".join(why)))
    except Exception as e:
        skipped.append(f"{s}({str(e)[:30]})")
df = pd.DataFrame(rows).sort_values(["score", "rvol"], ascending=False)
out = io.StringIO()
print(f"Scanned {len(df)} of {len(syms)} symbols; skipped {len(skipped)}. NIFTY 20d {nret20:.1f}%.", file=out)
print(df.head(12).to_string(index=False), file=out)
print("\nWORST (avoid):\n" + df.tail(5)[["sym", "score", "why"]].to_string(index=False), file=out)
open("research/reports/market_scan.txt", "w").write(out.getvalue()); print(out.getvalue())

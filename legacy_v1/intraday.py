"""15-minute live technical-analysis agent. SIGNAL ONLY: it never places orders.

  python intraday.py                       watch config.WATCHLIST, every 15 min
  python intraday.py --symbols TCS INFY    specific stocks
  python intraday.py --once                one pass now (works after hours on last session)
  python intraday.py --groww               your Groww account: holdings -> SELL alerts
  python intraday.py --groww --trade       also ask 'yes' to place each order (dry run unless GROWW_LIVE=1)
  python intraday.py --once --demo         fake data, for testing the code

Each cycle (just after a 15-min candle closes) it fetches candles, computes
indicators, applies the rules in signal(), and writes an annotated chart to
charts/SYMBOL.png (candles, EMA9/21, VWAP, support/resistance, entry/SL/targets,
BUY/EXIT markers). Alerts print to the console; you place the trade yourself.
"""
import argparse
import datetime as dt
import os
import select
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import zoneinfo

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

import config
import data
import store
import indicators as ind

IST = zoneinfo.ZoneInfo("Asia/Kolkata")
OPEN, CLOSE = dt.time(9, 15), dt.time(15, 30)
NO_NEW_AFTER, SQUARE_OFF = dt.time(14, 45), dt.time(15, 15)
SL_ATR, T1_R, T2_R = 1.5, 1.5, 2.5      # stop = 1.5 ATR; targets in R multiples


# ---------- data ----------
G = None   # Groww client when --groww is used


def fetch15(sym, demo=False, period="10d"):
    if demo:
        return _demo15(sym)
    if G is not None:
        import groww_broker as gb
        df = gb.fetch_15m(G, sym)
        df.index = df.index.tz_localize(IST) if df.index.tz is None else df.index.tz_convert(IST)
        return df
    df = data.fetch(sym, period=period, interval="15m")
    df.index = df.index.tz_convert(IST) if df.index.tz else df.index.tz_localize("UTC").tz_convert(IST)
    return df


def _demo15(sym, days=6):
    d = data.demo(sym, n=days * 25)
    idx = []
    for day in pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=days):
        idx += list(pd.date_range(f"{day.date()} 09:15", periods=25, freq="15min", tz=IST))
    d.index = idx[-len(d):]
    return d


# ---------- indicators ----------
def add_intraday(df):
    d = df.copy()
    day = d.index.date
    d["ema9"], d["ema21"] = ind.ema(d.close, 9), ind.ema(d.close, 21)
    d["rsi"], d["atr"] = ind.rsi(d.close), ind.atr(d)
    tp = (d.high + d.low + d.close) / 3
    g = pd.Series(day, index=d.index)
    d["vwap"] = (tp * d.volume).groupby(g).cumsum() / d.volume.groupby(g).cumsum()
    d["vol_avg"] = d.volume.rolling(20).mean()
    d["hh20"] = d.high.rolling(20).max().shift()
    # opening range = first two candles (9:15-9:45) of each day
    first = d.groupby(g).head(2)
    d["orh"] = first.groupby(first.index.date)["high"].max().reindex(day).values
    d["orh"] = d["orh"].where(d.index.time > dt.time(9, 30))
    return d


def levels(d, lookback=120, k=3):
    """Support/resistance from swing pivots, nearest to last close."""
    x = d.tail(lookback)
    hi, lo, out = x.high.values, x.low.values, []
    for i in range(k, len(x) - k):
        if hi[i] == hi[i - k:i + k + 1].max():
            out.append(("R", hi[i]))
        if lo[i] == lo[i - k:i + k + 1].min():
            out.append(("S", lo[i]))
    px = float(d.close.iloc[-1])
    sup = sorted({round(v, 2) for t, v in out if t == "S" and v < px}, reverse=True)[:2]
    res = sorted({round(v, 2) for t, v in out if t == "R" and v > px})[:2]
    return sup, res


# ---------- rules ----------
def signal(d, held=None):
    """Evaluate the last COMPLETED candle. Returns dict with action BUY / EXIT / HOLD / WAIT."""
    r, p = d.iloc[-1], d.iloc[-2]
    t = d.index[-1].time()
    reasons = []

    trend = r.close > r.vwap and r.ema9 > r.ema21
    mom = 50 <= r.rsi <= 72
    brk = r.close > r.hh20 or (pd.notna(r.orh) and p.close <= r.orh < r.close)
    vol = r.volume > 1.3 * r.vol_avg
    score = int(trend) * 2 + int(mom) + int(brk) * 2 + int(vol)
    if trend: reasons.append("above VWAP, EMA9>EMA21")
    if mom: reasons.append(f"RSI {r.rsi:.0f}")
    if brk: reasons.append("breakout")
    if vol: reasons.append("volume surge")

    out = {"time": d.index[-1], "close": float(r.close), "score": score,
           "reasons": reasons, "action": "WAIT", "plan": None}

    if held:  # manage an open position you told us about
        if r.close <= held["sl"]:
            out.update(action="EXIT", reasons=["stop-loss hit"])
        elif r.close < r.vwap and r.ema9 < r.ema21:
            out.update(action="EXIT", reasons=["trend broke: below VWAP, EMA9<EMA21"])
        elif t >= SQUARE_OFF:
            out.update(action="EXIT", reasons=["square-off time"])
        else:
            out.update(action="HOLD", reasons=[f"T1 {held['t1']}" + (" REACHED, trail stop" if r.close >= held["t1"] else "")])
        return out

    if score >= 5 and t < NO_NEW_AFTER:
        swing_low = float(d.low.tail(6).min())
        sl = min(float(r.close) - SL_ATR * float(r.atr), swing_low)
        risk = float(r.close) - sl
        if risk > 0 and T2_R >= config.MIN_RR:
            qty = int(min(config.CAPITAL * config.RISK_PER_TRADE_PCT / 100 / risk,
                          config.CAPITAL * config.MAX_POSITION_PCT / 100 / r.close))
            out["action"] = "BUY"
            out["plan"] = {"entry": round(float(r.close), 2), "sl": round(sl, 2),
                           "t1": round(r.close + T1_R * risk, 2),
                           "t2": round(r.close + T2_R * risk, 2), "qty": qty,
                           "risk_inr": round(qty * risk, 2)}
    return out


# ---------- chart ----------
def draw(sym, d, sig, bars=75, path=None):
    x = d.tail(bars).reset_index()
    sup, res = levels(d)
    fig, (ax, axv) = plt.subplots(2, 1, figsize=(13, 8), sharex=True,
                                  gridspec_kw={"height_ratios": [4, 1]})
    for i, c in x.iterrows():
        col = "#1a9850" if c.close >= c.open else "#d73027"
        ax.plot([i, i], [c.low, c.high], color=col, lw=1)
        ax.add_patch(plt.Rectangle((i - .3, min(c.open, c.close)), .6,
                                   max(abs(c.close - c.open), 1e-6), color=col))
        axv.bar(i, c.volume, color=col, width=.7)
    ax.plot(x.ema9, color="#2166ac", lw=1, label="EMA9")
    ax.plot(x.ema21, color="#f39c12", lw=1, label="EMA21")
    ax.plot(x.vwap, color="#8e44ad", lw=1.4, ls="--", label="VWAP")
    for v in sup: ax.axhline(v, color="green", ls=":", lw=1); ax.text(0, v, f" S {v}", color="green", va="bottom", fontsize=8)
    for v in res: ax.axhline(v, color="red", ls=":", lw=1); ax.text(0, v, f" R {v}", color="red", va="bottom", fontsize=8)
    n = len(x) - 1
    if sig["action"] == "BUY" and sig["plan"]:
        pl = sig["plan"]
        ax.scatter(n, x.low.iloc[-1] * .999, marker="^", s=160, color="lime", edgecolor="k", zorder=5)
        for k, col in (("sl", "red"), ("t1", "green"), ("t2", "darkgreen")):
            ax.hlines(pl[k], n, n + 6, color=col, lw=2); ax.text(n + 6.2, pl[k], f"{k.upper()} {pl[k]}", color=col, va="center", fontsize=9)
        ax.hlines(pl["entry"], n, n + 6, color="k", lw=2); ax.text(n + 6.2, pl["entry"], f"ENTRY {pl['entry']}", va="center", fontsize=9)
    elif sig["action"] == "EXIT":
        ax.scatter(n, x.high.iloc[-1] * 1.001, marker="v", s=160, color="red", edgecolor="k", zorder=5)
    ax.set_xlim(-1, n + 14)
    step = max(1, len(x) // 10)
    axv.set_xticks(range(0, len(x), step))
    axv.set_xticklabels([t.strftime("%d %H:%M") for t in x.iloc[:, 0][::step]], rotation=30, fontsize=8)
    ax.set_title(f"{sym} 15m | {sig['action']} (score {sig['score']}/6) | {', '.join(sig['reasons'])}")
    ax.legend(loc="upper left", fontsize=8)
    ax.grid(alpha=.2)
    os.makedirs("charts", exist_ok=True)
    path = path or f"charts/{sym}.png"
    fig.tight_layout(); fig.savefig(path, dpi=110); plt.close(fig)
    return path


# ---------- notifications ----------
def notify(title, msg):
    """Console + macOS banner with sound + Telegram (if TELEGRAM_BOT_TOKEN/CHAT_ID set)."""
    print(f"\a*** {title}: {msg}")
    try:
        subprocess.run(["osascript", "-e",
                        f'display notification "{msg}" with title "{title}" sound name "Glass"'],
                       check=False, timeout=5)
    except Exception:
        pass
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if tok and chat:
        try:
            body = urllib.parse.urlencode({"chat_id": chat, "text": f"{title}\n{msg}"}).encode()
            urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", body, timeout=10)
        except Exception as e:
            print("telegram failed:", e)


SENT = {}   # (symbol, action) -> candle time already alerted, to avoid repeats
HOLD_STOP_PCT = 3.0   # for your Groww holdings: SELL alert if close is this far below your average price


def load_positions(a):
    """Your Groww holdings -> {symbol: {sl, t1, avg, qty}} so SELL alerts work."""
    if G is None:
        return {}
    import groww_broker as gb
    pos = {}
    for sym, h in gb.my_holdings(G).items():
        pos[sym] = {"sl": round(h["avg"] * (1 - HOLD_STOP_PCT / 100), 2),
                    "t1": round(h["avg"] * 1.05, 2), "avg": h["avg"], "qty": h["qty"]}
    return pos


# ---------- confirm-to-trade (only with --trade) ----------
B = None            # groww_broker.Broker when --trade is used
CONFIRM_SECS = 120  # unanswered prompts expire; the setup is stale after that


def confirm(question):
    print(f"\a{question} Type yes within {CONFIRM_SECS}s: ", end="", flush=True)
    r, _, _ = select.select([sys.stdin], [], [], CONFIRM_SECS)
    ans = sys.stdin.readline().strip().lower() if r else ""
    if not r:
        print("(timed out, skipped)")
    return ans == "yes"


def trade_buy(sym, p):
    import risk
    st = risk.load()
    price = B.ltp(sym)
    ok, why = risk.check_new_order(st, sym, p["qty"], price, p["entry"])
    print(f"{sym}: planned {p['entry']}, now {price} [{why}]")
    if not ok or not confirm(f"BUY {p['qty']} {sym} near {price}, SL {p['sl']}?"):
        return
    oid = B.buy_limit(sym, p["qty"], price * 1.002)
    if B.wait_fill(oid) != "FILLED":
        print("Buy not filled, cancelling."); B.cancel(oid); return
    try:
        gtt = B.stop_loss_gtt(sym, p["qty"], p["sl"])
    except Exception as e:
        print(f"!!! STOP-LOSS FAILED for {sym}: {e}\n!!! Place it manually in Groww NOW.")
        gtt = None
    st["positions"][sym] = {"qty": p["qty"], "entry": price, "sl": p["sl"],
                            "t1": p["t1"], "t2": p["t2"], "gtt": gtt}
    st["new_today"] += 1
    risk.save(st)
    print(f"{sym}: bought and recorded.")


def trade_sell(sym, qty):
    import risk
    st = risk.load()
    price = B.ltp(sym)
    if not confirm(f"SELL {qty:g} {sym} near {price}?"):
        return
    g = st["positions"].get(sym, {}).get("gtt")
    if g:
        B.cancel_gtt(g)
    B.sell_limit(sym, int(qty), price * 0.998)
    st["positions"].pop(sym, None)
    risk.save(st)
    print(f"{sym}: sell order sent. Verify the fill in the Groww app.")


# ---------- loop ----------
def run_once(symbols, demo, positions, auto=None):
    for sym in symbols:
        try:
            d = add_intraday(fetch15(sym, demo))
            d = d.iloc[:-1] if _candle_open(d) else d       # drop still-forming candle
            sig = signal(d, positions.get(sym))
            path = draw(sym, d, sig)
        except Exception as e:
            print(f"{sym}: skipped ({e})"); continue
        line = f"[{sig['time']:%d %b %H:%M}] {sym:10s} {sig['action']:5s} close {sig['close']:.2f}  score {sig['score']}  {', '.join(sig['reasons'])}"
        if sig["plan"]:
            p = sig["plan"]
            line += f"\n    >>> BUY ~{p['entry']}  SL {p['sl']}  T1 {p['t1']}  T2 {p['t2']}  qty {p['qty']}  risk Rs{p['risk_inr']}"
        print(line, f"-> {path}")
        store.log_signal(sym, sig)
        key = (sym, sig["action"])
        if sig["action"] in ("BUY", "EXIT") and SENT.get(key) != sig["time"]:
            SENT[key] = sig["time"]
            if sig["action"] == "BUY":
                p = sig["plan"]
                notify(f"BUY NOW: {sym}", f"~{p['entry']} SL {p['sl']} T1 {p['t1']} T2 {p['t2']} qty {p['qty']} ({', '.join(sig['reasons'])})")
                if auto and p["qty"] >= 1:
                    auto.try_buy(sym, p)
                elif B and p["qty"] >= 1:
                    trade_buy(sym, p)
            else:
                h = positions.get(sym, {})
                pl = f" P&L {(sig['close'] - h['avg']) * h['qty']:+.0f}" if "avg" in h else ""
                notify(f"SELL NOW: {sym}", f"close {sig['close']:.2f}, qty {h.get('qty', '?')}{pl} - {', '.join(sig['reasons'])}")
                if auto and sym in positions:
                    auto.sell_all(sym, ", ".join(sig["reasons"]))
                elif B and h.get("qty"):
                    trade_sell(sym, h["qty"])


def _candle_open(d):
    now = dt.datetime.now(IST)
    return d.index[-1].date() == now.date() and now < d.index[-1] + dt.timedelta(minutes=15)


def market_open(now):
    return now.weekday() < 5 and OPEN <= now.time() <= CLOSE


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="*")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--groww", action="store_true",
                    help="use your Groww account: its candles + your holdings for SELL alerts")
    ap.add_argument("--trade", action="store_true",
                    help="after each alert, ask 'yes' to place the order (needs --groww; "
                         "dry run unless GROWW_LIVE=1)")
    ap.add_argument("--paper", action="store_true",
                    help="with --trade: simulate orders on a paper broker (no Groww orders; works without --groww)")
    a = ap.parse_args()
    global G, B
    symbols = list(a.symbols or config.WATCHLIST)
    positions = {}
    if a.groww:
        import groww_broker as gb
        G = gb.login()
        positions = load_positions(a)
        symbols = sorted(set(symbols) | set(positions))   # always watch what you hold
        if a.trade:
            B = gb.Broker(G)
            if config.MODE != "LIVE" and B.live:
                raise SystemExit("GROWW_LIVE=1 but config.MODE is not LIVE. Refusing.")
            print("TRADE MODE:", "LIVE (real money)" if B.live else "DRY RUN (set GROWW_LIVE=1 for real orders)")
        print(f"Groww connected. Holdings watched for SELL: {sorted(positions) or 'none'}")
    if a.paper:
        import paper
        a.trade = True
        B = paper.PaperBroker(lambda sym: float(fetch15(sym, a.demo).close.iloc[-1]))
        print("PAPER MODE: orders are simulated and stored in agent.db")
    elif a.trade and not a.groww:
        raise SystemExit("--trade needs --groww (or use --paper)")
    if a.once:
        return run_once(symbols, a.demo, positions)
    while True:
        now = dt.datetime.now(IST)
        if market_open(now):
            time.sleep(8)  # let the data vendor publish the closed candle
            if a.groww:
                positions = load_positions(a)   # pick up trades you made meanwhile
            run_once(symbols, a.demo, positions)
        nxt = (now.replace(second=0, microsecond=0) + dt.timedelta(minutes=15 - now.minute % 15))
        time.sleep(max(5, (nxt - dt.datetime.now(IST)).total_seconds()))


if __name__ == "__main__":
    main()

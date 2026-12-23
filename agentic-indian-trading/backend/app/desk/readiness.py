"""Pre-trade readiness: the checklist a senior trader runs BEFORE any index option, option strategy or future.
Nothing is bought or sold until: the desk has observed the open and locked its plan, no severe event is live, the 5m / 10m / 15m /
1h / daily charts agree with the trade's direction, momentum is not against it, price has room to run before the next level,
global markets and heavyweight news do not argue against it, option volatility suits the structure, and the cost of getting
in is small next to the stop. Every check carries its reason. Pure functions (no I/O) so each rule is unit-tested.
A GO is "nothing is obviously wrong", not a forecast: no checklist can promise profit."""
from __future__ import annotations

from datetime import datetime, time
from typing import Any, Dict, List, Optional

import pandas as pd

from ..agents import confirm
from ..strategies import indicators as ind

HEAVY = {"NIFTY": ["RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS", "BHARTIARTL", "ITC", "LT"],
         "BANKNIFTY": ["HDFCBANK", "ICICIBANK", "SBIN", "KOTAKBANK", "AXISBANK"],
         "SENSEX": ["RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "TCS", "BHARTIARTL", "ITC", "LT"],
         "FINNIFTY": ["HDFCBANK", "ICICIBANK", "KOTAKBANK", "AXISBANK", "SBIN", "BAJFINANCE"],
         "NIFTYIT": ["INFY", "TCS", "HCLTECH", "WIPRO"], "NIFTYAUTO": ["MARUTI", "TATAMOTORS", "M&M", "BAJAJ-AUTO", "EICHERMOT"],
         "NIFTYPHARMA": ["SUNPHARMA", "CIPLA", "DRREDDY", "DIVISLAB"], "NIFTYFMCG": ["ITC", "HINDUNILVR", "NESTLEIND", "BRITANNIA", "TATACONSUM"],
         "NIFTYMETAL": ["TATASTEEL", "HINDALCO", "JSWSTEEL", "VEDL"]}
PASS, WARN, FAIL = "PASS", "WARN", "FAIL"


# ---------------------------------------------------------------- deep technicals
def tf_read(df: pd.DataFrame, label: str, intraday: bool = True) -> Dict[str, Any]:
    """One timeframe: trend (EMA stack, VWAP / EMA50), momentum (RSI, MACD), strength (ADX), Supertrend, Bollinger position."""
    if df is None or len(df) < (24 if intraday else 30):
        return {"tf": label, "state": "N/A", "why": "not enough bars"}
    a = ind.add_all(df)
    L = a.iloc[-1]
    px = float(L["close"])
    sig: List[int] = []
    sig.append(1 if px > L["ema20"] else -1)
    sig.append(1 if L["ema9"] > L["ema20"] else -1)
    if intraday and pd.notna(L["vwap"]):
        sig.append(1 if px > L["vwap"] else -1)
    elif pd.notna(L["ema50"]):
        sig.append(1 if px > L["ema50"] else -1)
    sig.append(1 if L["macd_hist"] > 0 else -1)
    sig.append(1 if L["st_dir"] > 0 else -1)
    sig.append(1 if L["rsi"] > 50 else -1)
    net = sum(sig)
    state = "BULL" if net >= 3 else "BEAR" if net <= -3 else "MIXED"
    bb = (px - L["bb_lo"]) / (L["bb_up"] - L["bb_lo"]) if pd.notna(L["bb_up"]) and L["bb_up"] != L["bb_lo"] else 0.5
    return {"tf": label, "state": state, "net": net, "of": len(sig), "rsi": round(float(L["rsi"]), 1), "adx": round(float(L["adx"]), 1) if pd.notna(L["adx"]) else None,
            "macd_hist": round(float(L["macd_hist"]), 3), "supertrend": "UP" if L["st_dir"] > 0 else "DOWN", "bb_pos": round(float(bb), 2),
            "close": round(px, 2), "ema20": round(float(L["ema20"]), 2), "atr": round(float(L["atr"]), 2) if pd.notna(L["atr"]) else None}


def deep_technicals(df5: pd.DataFrame, daily: pd.DataFrame) -> Dict[str, Any]:
    tfs = [tf_read(df5, "5m")]
    for m, lab in ((10, "10m"), (15, "15m"), (60, "1h")):
        try:
            tfs.append(tf_read(confirm.resample_complete(df5, m), lab))
        except Exception:
            tfs.append({"tf": lab, "state": "N/A", "why": "resample failed"})
    tfs.append(tf_read(daily[["open", "high", "low", "close"]].assign(volume=daily["volume"] if "volume" in daily else 0.0), "daily", intraday=False))
    last3 = df5["close"].iloc[-4:]
    move3 = (float(last3.iloc[-1]) / float(last3.iloc[0]) - 1) * 100 if len(last3) == 4 else 0.0
    today = df5[df5.index.date == df5.index[-1].date()]
    return {"tfs": tfs, "last3_move_pct": round(move3, 3), "price": round(float(df5["close"].iloc[-1]), 2),
            "day_high": round(float(today["high"].max()), 2), "day_low": round(float(today["low"].min()), 2)}


# ---------------------------------------------------------------- the checklist
def _c(name: str, status: str, why: str) -> Dict[str, str]:
    return {"check": name, "status": status, "why": why}


def evaluate(*, direction: str, instrument: str, index: str, now: datetime, desk: Dict[str, Any], deep: Dict[str, Any], glob: Optional[Dict[str, Any]],
             news: Optional[Dict[str, Any]], iv: Optional[Dict[str, Any]], analysis: Dict[str, Any], stop_rs: float, entry_before: str = "14:00") -> Dict[str, Any]:
    """direction: UP / DOWN / NEUTRAL. instrument: long_premium | short_premium | future | spread_debit | spread_credit | neutral."""
    ch: List[Dict[str, str]] = []
    # 1 desk plan
    st = desk.get("status")
    if st == "OBSERVING":
        ch.append(_c("Desk plan", FAIL, "the desk is still observing the open (09:15-09:45); no entries until the plan is locked"))
    elif not desk.get("plan_ok"):
        ch.append(_c("Desk plan", FAIL, desk.get("plan_why") or "no fresh desk plan"))
    else:
        ch.append(_c("Desk plan", PASS, "plan locked and fresh"))
    # 2 time window
    t = now.time()
    if t < time(9, 45) or t >= time.fromisoformat(entry_before):
        ch.append(_c("Entry window", FAIL, f"outside 09:45-{entry_before}"))
    else:
        ch.append(_c("Entry window", PASS, "inside the entry window"))
    # 3 event risk
    ch.append(_c("Event risk", FAIL, "verified severe market news is live") if desk.get("event_risk") else _c("Event risk", PASS, "no verified severe news"))
    # 4 desk bias vs direction
    bias = desk.get("bias", "NEUTRAL")
    if direction == "UP":
        ch.append(_c("Desk bias", FAIL, f"desk is {bias}: no bullish trade against it") if bias == "BEARISH" else _c("Desk bias", PASS if bias == "BULLISH" else WARN, f"desk bias {bias}"))
    elif direction == "DOWN":
        ch.append(_c("Desk bias", FAIL, f"desk is {bias}: no bearish trade against it") if bias == "BULLISH" else _c("Desk bias", PASS if bias == "BEARISH" else WARN, f"desk bias {bias}"))
    else:
        ch.append(_c("Desk bias", PASS if bias == "NEUTRAL" else WARN, f"range trade wants a NEUTRAL market; desk bias {bias}"))
    # 5 multi-timeframe alignment
    tfs = [x for x in deep["tfs"] if x.get("state") in ("BULL", "BEAR", "MIXED")]
    want = {"UP": "BULL", "DOWN": "BEAR"}.get(direction)
    desc = ", ".join(f"{x['tf']} {x['state']}" for x in tfs)
    if want:
        agree = sum(1 for x in tfs if x["state"] == want)
        opposed = sum(1 for x in tfs if x["state"] not in (want, "MIXED"))
        intraday_ok = all(x["state"] == want for x in tfs if x["tf"] in ("5m", "15m") )
        if opposed >= 2 or agree < 2:
            ch.append(_c("Timeframe alignment", FAIL, f"only {agree}/{len(tfs)} timeframes agree ({desc})"))
        elif agree >= 3 and intraday_ok:
            ch.append(_c("Timeframe alignment", PASS, f"{agree}/{len(tfs)} agree incl. 5m and 15m ({desc})"))
        else:
            ch.append(_c("Timeframe alignment", WARN, f"{agree}/{len(tfs)} agree, 5m/15m not both confirmed ({desc})"))
    else:
        ranging = sum(1 for x in tfs if x["state"] == "MIXED")
        ch.append(_c("Timeframe alignment", PASS if ranging >= 2 else WARN, f"range trade; {ranging} timeframe(s) mixed ({desc})"))
    # 6 momentum: last three 5m bars and RSI extremes
    m3, r5 = deep["last3_move_pct"], next((x.get("rsi") for x in deep["tfs"] if x["tf"] == "5m"), None)
    if want and ((direction == "UP" and m3 < -0.05) or (direction == "DOWN" and m3 > 0.05)):
        ch.append(_c("Momentum", FAIL, f"the last three 5m bars moved {m3:+.2f}% against a {direction} trade"))
    elif want and r5 is not None and ((direction == "UP" and r5 > 75) or (direction == "DOWN" and r5 < 25)):
        ch.append(_c("Momentum", WARN, f"5m RSI {r5}: the move is stretched, chasing it"))
    else:
        ch.append(_c("Momentum", PASS, f"last three 5m bars {m3:+.2f}%" + (f", 5m RSI {r5}" if r5 is not None else "")))
    # 7 trend strength
    adx15 = next((x.get("adx") for x in deep["tfs"] if x["tf"] == "15m"), None)
    if adx15 is not None:
        if want:
            ch.append(_c("Trend strength", PASS if adx15 >= 20 else WARN, f"15m ADX {adx15}: " + ("trending" if adx15 >= 20 else "weak trend, directional trades whipsaw")))
        else:
            ch.append(_c("Trend strength", PASS if adx15 < 20 else WARN, f"15m ADX {adx15}: " + ("range-bound, suits a premium-selling range trade" if adx15 < 20 else "trending, a range trade is at risk")))
    # 8 room to the next level
    px, atr = deep["price"], next((x.get("atr") for x in deep["tfs"] if x["tf"] == "15m"), None) or 0.0
    lv = desk.get("levels") or {}
    if want and atr:
        cands = [lv.get("s1"), lv.get("day_low"), lv.get("or_low"), lv.get("prev_low")] if direction == "DOWN" else [lv.get("r1"), lv.get("day_high"), lv.get("or_high"), lv.get("prev_high")]
        gaps = [abs(px - c) for c in cands if c and ((direction == "DOWN" and c <= px) or (direction == "UP" and c >= px))]
        room = min(gaps) if gaps else None
        if room is not None and room < 0.5 * atr:
            where = "price is sitting right at" if room < 5 else f"only {room:.0f} points to"
            ch.append(_c("Room to run", WARN, f"{where} the next {'support' if direction == 'DOWN' else 'resistance'} (less than half the 15m ATR of {atr:.0f} points), so little room before the move may stall"))
        else:
            ch.append(_c("Room to run", PASS, "no opposing level within half an ATR" if room is None else f"nearest opposing level {room:.0f} points away"))
    # 9 global backdrop
    if glob and glob.get("ok_count", 0) >= 5:
        gb = glob["bias"]
        if want and ((direction == "UP" and gb == "BEARISH") or (direction == "DOWN" and gb == "BULLISH")):
            ch.append(_c("Global markets", WARN, f"global backdrop {gb} (score {glob['score']:+d}) argues against a {direction} trade (warning only: replay showed blocking on it cost profit)"))
        else:
            ch.append(_c("Global markets", PASS, f"global backdrop {gb} (score {glob['score']:+d})"))
    else:
        ch.append(_c("Global markets", WARN, "global cues unavailable"))
    # 10 heavyweight news / fundamentals
    if news is not None:
        neg = [s for s, v in news.items() if v.get("risk") == "HIGH"]
        sent = sum(v.get("sentiment", 0) for v in news.values())
        if neg:
            ch.append(_c("Heavyweight news", FAIL, f"high-risk verified news on {', '.join(neg)}"))
        elif (direction == "UP" and sent <= -2) or (direction == "DOWN" and sent >= 2):
            ch.append(_c("Heavyweight news", WARN, f"verified headlines on the index heavyweights net {sent:+d}, against the trade"))
        else:
            ch.append(_c("Heavyweight news", PASS, f"no high-risk news on the heavyweights (net sentiment {sent:+d})"))
    else:
        ch.append(_c("Heavyweight news", WARN, "heavyweight news unavailable"))
    # 11 volatility fit
    if iv and iv.get("available") and instrument != "future":
        pc = iv["percentile"]
        if instrument in ("long_premium", "spread_debit") and pc >= 80:
            ch.append(_c("Option volatility", WARN, f"IV percentile {pc}%: options are expensive to BUY"))
        elif instrument in ("short_premium", "spread_credit", "neutral") and pc <= 20:
            ch.append(_c("Option volatility", WARN, f"IV percentile {pc}%: selling pays little for the risk"))
        else:
            ch.append(_c("Option volatility", PASS, f"IV percentile {pc}% suits a {instrument.replace('_', ' ')}"))
    # 12 costs vs stop and reward
    cost, stop = float(analysis.get("entry_cost") or 0.0), float(stop_rs or 0.0)
    if stop > 0 and cost > 0.25 * stop:
        ch.append(_c("Cost of entry", FAIL, f"spread + charges ≈ Rs {cost:,.0f} is {cost / stop * 100:.0f}% of the Rs {stop:,.0f} stop"))
    elif stop > 0 and cost > 0.15 * stop:
        ch.append(_c("Cost of entry", WARN, f"spread + charges ≈ Rs {cost:,.0f} is {cost / stop * 100:.0f}% of the stop"))
    else:
        ch.append(_c("Cost of entry", PASS, f"spread + charges ≈ Rs {cost:,.0f}, small next to the Rs {stop:,.0f} stop"))
    rr = analysis.get("reward_risk")
    if rr is not None and rr < 1.0 and instrument not in ("short_premium", "spread_credit", "neutral"):
        ch.append(_c("Reward : risk", WARN, f"reward:risk {rr} is below 1"))
    elif rr is not None and instrument in ("short_premium", "spread_credit", "neutral") and rr < 0.4:
        ch.append(_c("Reward : risk", WARN, f"reward:risk {rr}: a credit this thin needs a very high win rate"))
    elif rr is not None:
        ch.append(_c("Reward : risk", PASS, f"reward:risk {rr}"))
    # 13 expiry proximity
    dte = analysis.get("days_to_expiry")
    if dte is not None and dte < 1.0 and instrument in ("long_premium", "spread_debit", "short_premium", "spread_credit", "neutral"):
        ch.append(_c("Expiry", WARN, f"{dte:.1f} days to expiry: gamma is extreme, small moves swing the premium"))
    n_fail = sum(1 for c in ch if c["status"] == FAIL)
    n_warn = sum(1 for c in ch if c["status"] == WARN)
    verdict = "NO" if n_fail else "WAIT" if n_warn >= 3 else "GO"
    why = [f"{c['check']}: {c['why']}" for c in ch if c["status"] == FAIL] or [f"{c['check']}: {c['why']}" for c in ch if c["status"] == WARN][:3]
    return {"verdict": verdict, "checks": ch, "fails": n_fail, "warns": n_warn, "passes": len(ch) - n_fail - n_warn, "direction": direction,
            "instrument": instrument, "index": index, "headline": f"{verdict}: " + ("; ".join(why) if why else "all checks passed"),
            "disclaimer": "A GO means nothing obvious argues against the trade. It is not a forecast and not a promise of profit."}


def direction_of(analysis: Dict[str, Any], legs: Optional[List[Dict[str, Any]]] = None) -> str:
    """Net directional view of a position from its delta (index points per point): clearly positive UP, clearly negative DOWN, else NEUTRAL."""
    d = float((analysis.get("greeks") or analysis.get("position") or {}).get("delta", 0.0))
    lot = 1.0
    if legs:
        lot = max(sum(int(l.get("lots", 1)) for l in legs), 1)
    thr = 8.0 * lot
    return "UP" if d > thr else "DOWN" if d < -thr else "NEUTRAL"


def instrument_of(legs: List[Dict[str, Any]]) -> str:
    kinds = {l["kind"] for l in legs}
    if "FUT" in kinds:
        return "future"
    if len(legs) == 1:
        return "long_premium" if legs[0]["side"] == "BUY" else "short_premium"
    net_credit = sum((1 if l["side"] == "SELL" else -1) * 1 for l in legs) > 0
    buys = sum(1 for l in legs if l["side"] == "BUY"); sells = len(legs) - buys
    if buys == sells and len(legs) in (2, 4):
        return "spread_credit" if net_credit_hint(legs) else "spread_debit"
    return "short_premium" if sells > buys else "long_premium"


def net_credit_hint(legs: List[Dict[str, Any]]) -> bool:
    """Credit when the SOLD leg is closer to the money than the bought one (can't know prices here, so use strikes)."""
    ce = [l for l in legs if l["kind"] == "CE"]; pe = [l for l in legs if l["kind"] == "PE"]
    for grp, sign in ((ce, 1), (pe, -1)):
        if len(grp) == 2:
            sold = [l for l in grp if l["side"] == "SELL"]; bought = [l for l in grp if l["side"] == "BUY"]
            if sold and bought:
                return (sold[0]["strike"] - bought[0]["strike"]) * sign < 0
    return False

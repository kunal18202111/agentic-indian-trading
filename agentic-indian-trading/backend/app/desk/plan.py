"""Trading desk: the 'senior trader' that works before and alongside the engines.

09:15-09:45  OBSERVING : reads the market (daily trend, gap, VWAP, EMAs, 15m chart, opening range, VIX, breadth, headlines),
                         finds candidate stocks and index options, researches news, and writes a plan. No entries are allowed.
09:45        LOCKED    : the plan is final for the day (bias, trigger levels, contracts, stock ideas).
after 09:45  ACTIVE    : the plan is refreshed every 5 minutes, but the engines may only trade what it allows:
                         a CALL/long needs a market that is not BEARISH, a PUT/short needs one that is not BULLISH, and no entry
                         is allowed while verified severe market news is live.
It never places an order. It produces a written plan and a yes/no gate (`allows`). Nothing here predicts profit."""
from __future__ import annotations

import json
import threading
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

from ..agents import confirm
from ..options import paper as op
from ..strategies import indicators as ind

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[3]
STATE = ROOT / "data" / "desk_plan.json"
OPEN, LOCK_AT, CLOSE = time(9, 15), time(9, 45), time(15, 30)
BULL_AT, BEAR_AT = 5, -5            # score thresholds
_lock = threading.Lock()


def status(now: datetime) -> str:
    t = now.astimezone(IST).time()
    if now.weekday() >= 5 or t < OPEN or t >= CLOSE:
        return "CLOSED"
    return "OBSERVING" if t < LOCK_AT else "ACTIVE"


def bias_of(score: float) -> str:
    return "BULLISH" if score >= BULL_AT else "BEARISH" if score <= BEAR_AT else "NEUTRAL"


def index_view(name: str, df5: pd.DataFrame, daily: pd.DataFrame, vix_chg: float, breadth: Optional[float], news_sent: int,
               now: datetime) -> Dict[str, Any]:
    """Score one index. Every point has a written reason so the plan can be read and challenged."""
    reasons: List[str] = []
    score = 0

    def add(pts: int, why: str) -> None:
        nonlocal score
        score += pts
        reasons.append(f"{pts:+d}  {why}")

    c = daily["close"]
    today = now.astimezone(IST).date()
    prev = daily.iloc[-2] if daily.index[-1].date() == today and len(daily) > 1 else daily.iloc[-1]
    e20, e50, e200 = (float(c.ewm(span=n, adjust=False).mean().iloc[-1]) for n in (20, 50, 200))
    a = ind.add_all(df5)
    t = a[a.index.date == a.index[-1].date()]
    last = t.iloc[-1]
    px, opn = float(last["close"]), float(t["open"].iloc[0])
    pc = float(prev["close"])
    add(1 if px > e20 else -1, f"daily: price {px:.0f} {'above' if px > e20 else 'below'} the 20-day EMA {e20:.0f}")
    add(1 if e20 > e50 else -1, f"daily: EMA20 {'above' if e20 > e50 else 'below'} EMA50 ({e50:.0f}): medium trend {'up' if e20 > e50 else 'down'}")
    gap = (opn / pc - 1) * 100
    if abs(gap) >= 0.3:
        add(1 if gap > 0 else -1, f"gap {gap:+.2f}% vs yesterday's close {pc:.0f}")
    drift = (px / opn - 1) * 100
    if abs(drift) >= 0.2:
        add(1 if drift > 0 else -1, f"trading {drift:+.2f}% from today's open {opn:.0f}")
    vw = float(last["vwap"])
    add(1 if px > vw else -1, f"{'above' if px > vw else 'below'} VWAP {vw:.0f}")
    add(1 if last["ema9"] > last["ema20"] else -1, f"5m EMA9 {'above' if last['ema9'] > last['ema20'] else 'below'} EMA20")
    up15 = confirm.tf_state(confirm.resample_complete(df5, 15))
    dn15 = confirm.tf_state(confirm.resample_complete(df5, 15), short=True)
    if up15["ok"]:
        add(2, "15m chart bullish (close>EMA20, EMA9>EMA20, above VWAP)")
    elif dn15["ok"]:
        add(-2, "15m chart bearish (close<EMA20, EMA9<EMA20, below VWAP)")
    else:
        reasons.append(" 0  15m chart mixed")
    orb = t.iloc[:6]                                         # 09:15-09:45
    or_hi, or_lo = float(orb["high"].max()), float(orb["low"].min())
    complete = len(orb) >= 6
    if px > or_hi and len(t) > 3:
        add(2, f"price above the opening range high {or_hi:.0f}")
    elif px < or_lo and len(t) > 3:
        add(-2, f"price below the opening range low {or_lo:.0f}")
    else:
        reasons.append(f" 0  inside the opening range {or_lo:.0f}-{or_hi:.0f}" + ("" if complete else " (still forming)"))
    if abs(vix_chg) >= 3:
        add(-1 if vix_chg > 0 else 1, f"India VIX {vix_chg:+.1f}% ({'fear rising' if vix_chg > 0 else 'fear easing'})")
    if breadth is not None and (breadth > 60 or breadth < 40):
        add(1 if breadth > 60 else -1, f"{breadth:.0f}% of the scanned stocks are advancing")
    if abs(news_sent) >= 2:
        add(1 if news_sent > 0 else -1, f"verified headlines net {'positive' if news_sent > 0 else 'negative'} ({news_sent:+d})")
    pv = (float(prev["high"]) + float(prev["low"]) + pc) / 3
    return {"name": name, "price": round(px, 2), "score": score, "bias": bias_of(score), "reasons": reasons,
            "levels": {"prev_high": round(float(prev["high"]), 2), "prev_low": round(float(prev["low"]), 2), "prev_close": round(pc, 2),
                       "pivot": round(pv, 2), "r1": round(2 * pv - float(prev["low"]), 2), "s1": round(2 * pv - float(prev["high"]), 2),
                       "ema20_daily": round(e20, 2), "ema50_daily": round(e50, 2), "ema200_daily": round(e200, 2),
                       "or_high": round(or_hi, 2), "or_low": round(or_lo, 2), "or_complete": complete, "vwap": round(vw, 2),
                       "day_high": round(float(t["high"].max()), 2), "day_low": round(float(t["low"].min()), 2)},
            "rsi": round(float(last["rsi"]), 1), "gap_pct": round(gap, 2)}


def option_plan(view: Dict[str, Any], spot: float, vix: float, now: datetime, max_loss_rs: float, stop_pct: float) -> Dict[str, Any]:
    """Which contract, what would trigger it, what it risks. Premiums are MODEL prices (Black-Scholes), not exchange quotes."""
    name = view["name"]
    sp = op.SPECS[name]
    exp = op.next_expiry(now.date(), sp["expiry_weekday"], sp["weekly"])
    strike = round(spot / sp["step"]) * sp["step"]
    lv = view["levels"]
    out: Dict[str, Any] = {"index": name, "expiry": exp.isoformat(), "lot": sp["lot"], "bias": view["bias"], "contracts": {}}
    for kind in ("CE", "PE"):
        mid = op.bs_price(kind, spot, strike, op.t_years(now, exp), vix / 100 * sp["iv_mult"])
        fill = round(mid + max(0.30, mid * 0.006), 2)
        risk = fill * stop_pct / 100 * sp["lot"]
        out["contracts"][kind] = {"strike": strike, "premium": round(fill, 2), "lot_cost": round(fill * sp["lot"]),
                                  "loss_at_stop": round(risk), "fits_risk_limit": risk <= max_loss_rs,
                                  "breakeven": round(strike + fill if kind == "CE" else strike - fill, 2)}
    out["call_trigger"] = {"above": lv["or_high"], "needs": "5m close above it, 10m and 15m bullish, held 3 scans",
                           "targets": [x for x in (lv["pivot"], lv["r1"], lv["prev_high"]) if x > lv["or_high"]][:2],
                           "invalid_below": lv["vwap"]}
    out["put_trigger"] = {"below": lv["or_low"], "needs": "5m close below it, 10m and 15m bearish, held 3 scans",
                          "targets": [x for x in (lv["s1"], lv["ema20_daily"], lv["prev_low"]) if x < lv["or_low"]][:2],
                          "invalid_above": lv["vwap"]}
    ok = [k for k, v in out["contracts"].items() if v["fits_risk_limit"]]
    out["tradable_within_risk_limit"] = bool(ok)
    out["preferred"] = ("CE" if view["bias"] == "BULLISH" else "PE" if view["bias"] == "BEARISH" else None)
    if not ok:
        out["note"] = f"one lot risks more than the Rs {max_loss_rs:.0f} limit at a {stop_pct:.0f}% stop: the engine will skip it"
    return out


def stock_ideas(radar: Optional[Dict[str, Any]], news: Dict[str, dict], market_bias: str) -> List[Dict[str, Any]]:
    out = []
    if not radar:
        return out
    for side, rows in (("BUY", radar.get("breakout_up", [])[:6]), ("SELL", radar.get("breakdown", [])[:6])):
        for r in rows:
            n = news.get(r["symbol"], {})
            heads = [i["title"] for i in n.get("items", []) if i.get("verified")][:2]
            avoid = None
            if n.get("risk") == "HIGH":
                avoid = "high-risk verified news"
            elif side == "BUY" and market_bias == "BEARISH":
                avoid = "long against a bearish market"
            elif side == "SELL" and market_bias == "BULLISH":
                avoid = "short against a bullish market"
            out.append({"symbol": r["symbol"], "side": side, "price": r["price"], "level": r["breakout_level"], "stop": r["stop"],
                        "risk_pct": r["risk_pct"], "checks": f"{r['score']}/6", "rvol": r["rvol"], "news_risk": n.get("risk", "UNKNOWN"),
                        "news_sentiment": n.get("sentiment", 0), "headlines": heads,
                        "verdict": f"AVOID: {avoid}" if avoid else "CANDIDATE: the engine still needs 15 min of observation and 5m/10m/15m confirmation"})
    return out


def narrative(plan: Dict[str, Any]) -> str:
    m = plan["market"]
    parts = [f"{plan['status']} {plan['as_of'][11:16]}. Market bias {m['bias']} (score {m['score']:+d})."]
    n = plan["indices"].get("NIFTY")
    if n and "error" in n:
        parts.append(f"NIFTY data unavailable right now ({n['error'][:60]}).")
    elif n:
        lv = n["levels"]
        parts.append(f"NIFTY {n['price']:.0f} is {n['bias'].lower()}; opening range {lv['or_low']:.0f}-{lv['or_high']:.0f}, VWAP {lv['vwap']:.0f}.")
    o = plan["options"].get("NIFTY")
    if o:
        if o["preferred"]:
            parts.append(f"Preference: NIFTY {'CALL' if o['preferred'] == 'CE' else 'PUT'}, but only on its trigger.")
        parts.append(f"Call trigger: 5m close above {o['call_trigger']['above']:.0f}. Put trigger: close below {o['put_trigger']['below']:.0f}.")
    if plan["event_risk"]:
        parts.append("EVENT RISK: verified severe market headline, no new entries.")
    cands = [i for i in plan["stocks"] if i["verdict"].startswith("CANDIDATE")]
    parts.append(f"{len(cands)} stock candidates after news and bias checks." if cands else "No stock candidate passes the news and bias checks yet.")
    return " ".join(parts)


class Desk:
    def __init__(self, bars_fn: Callable[[str], pd.DataFrame], daily_fn: Callable[[str], pd.DataFrame], vix_fn: Callable[[], Tuple[float, float]],
                 radar_fn: Callable[[], Optional[Dict[str, Any]]], news_fn: Callable[[List[str]], Dict[str, dict]],
                 market_news_fn: Callable[[], List[dict]], limits_fn: Callable[[], Tuple[float, float]] = lambda: (3500.0, 25.0)):
        self.bars_fn, self.daily_fn, self.vix_fn, self.radar_fn, self.news_fn, self.market_news_fn = bars_fn, daily_fn, vix_fn, radar_fn, news_fn, market_news_fn
        self.limits_fn = limits_fn                # (max loss per lot in Rs, premium stop %), read from the single config each refresh
        self.plan: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        try:
            p = json.load(open(STATE))
            return p if p.get("date") == date.today().isoformat() else {}
        except Exception:
            return {}

    def refresh(self, now: datetime) -> Dict[str, Any]:
        now = now.astimezone(IST)
        st = status(now)
        vix, vix_chg = self.vix_fn()
        radar = self.radar_fn()
        breadth = radar.get("advancing_pct") if radar else None
        heads = self.market_news_fn()
        verified = [h for h in heads if h.get("verified")]
        news_sent = sum(h.get("sentiment", 0) for h in verified)
        event = any(h.get("severe") for h in verified)
        views, opts = {}, {}
        for name in ("NIFTY", "BANKNIFTY"):
            try:
                v = index_view(name, self.bars_fn(name), self.daily_fn(name), vix_chg, breadth, news_sent, now)
                views[name] = v
                opts[name] = option_plan(v, v["price"], vix, now, *self.limits_fn())
            except Exception as e:
                views[name] = {"name": name, "error": f"{type(e).__name__}: {e}"[:160], "bias": "NEUTRAL", "score": 0, "reasons": []}
        good = [v for v in views.values() if "error" not in v]
        mscore = round(sum(v["score"] for v in good) / len(good)) if good else 0
        mbias = bias_of(mscore)
        prev_bias = (self.plan.get("market") or {}).get("bias")
        if self.plan.get("locked") and st == "ACTIVE":              # after the lock, a bias is only dropped when the score clearly fades
            if prev_bias == "BULLISH" and mscore > 2: mbias = "BULLISH"
            elif prev_bias == "BEARISH" and mscore < -2: mbias = "BEARISH"
        syms = [r["symbol"] for r in (radar or {}).get("breakout_up", [])[:6] + (radar or {}).get("breakdown", [])[:6]]
        news = self.news_fn(syms) if syms else {}
        plan = {"date": now.date().isoformat(), "as_of": now.isoformat(), "status": st, "locked": st == "ACTIVE" or bool(self.plan.get("locked")),
                "market": {"bias": mbias, "score": mscore, "vix": round(vix, 2), "vix_change_pct": round(vix_chg, 2), "breadth_pct": breadth},
                "indices": views, "options": opts, "stocks": stock_ideas(radar, news, mbias), "event_risk": event,
                "headlines": heads[:10]}
        plan["summary"] = narrative(plan)
        if st == "ACTIVE" and not self.plan.get("locked_at"):
            plan["locked_at"] = now.isoformat()
        elif self.plan.get("locked_at"):
            plan["locked_at"] = self.plan["locked_at"]
        with _lock:
            self.plan = plan
            try:
                STATE.parent.mkdir(exist_ok=True)
                json.dump(plan, open(STATE, "w"), indent=1, default=str)
            except Exception:
                pass
        return plan

    # ---- the gate used by the engines ----
    def allows(self, direction: str, instrument: str, now: Optional[datetime] = None, index: str = "NIFTY") -> Tuple[bool, str]:
        """direction: 'UP' (call / long) or 'DOWN' (put / short). Fails closed when there is no plan yet."""
        now = (now or datetime.now(IST)).astimezone(IST)
        st = status(now)
        if st == "OBSERVING":
            return False, "desk is still observing (09:15-09:45): no entries until the plan is locked"
        p = self.plan
        if not p or p.get("date") != now.date().isoformat():
            return False, "desk has no plan for today yet"
        if p.get("as_of") and (now - datetime.fromisoformat(p["as_of"])).total_seconds() > 900:
            return False, "desk plan is more than 15 minutes old (refresh failing): no new entries"
        if p.get("event_risk"):
            return False, "desk: verified severe market news is live, no new entries"
        bias = (p["indices"].get(index, {}).get("bias") if instrument == "option" else None) or p["market"]["bias"]
        if direction == "UP" and bias == "BEARISH":
            return False, f"desk: {index if instrument == 'option' else 'market'} bias is BEARISH, no calls or longs"
        if direction == "DOWN" and bias == "BULLISH":
            return False, f"desk: {index if instrument == 'option' else 'market'} bias is BULLISH, no puts or shorts"
        return True, f"desk bias {bias}"

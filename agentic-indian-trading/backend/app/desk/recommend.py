"""Turns the desk plan and the pre-trade research checklist into explicit calls: BUY / SELL / WAIT, with the instrument, entry,
invalidation level, targets and the reasons. Rule-based and transparent: every call lists the checks behind it, and a call is only
BUY/SELL when the research gate says GO. It is the system's own opinion for the owner, not a forecast: no strategy tested in this
project has shown a proven edge, and the system is not a SEBI-registered investment adviser."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

NOTE = ("System-generated from its own rules; it can be wrong and no result is guaranteed. Not SEBI-registered advice. "
        "Size every position so the stop loss is an amount you can afford.")


def _confidence(rep: Dict[str, Any], deep: Dict[str, Any], want: str) -> str:
    tfs = [t for t in deep["tfs"] if t.get("state") in ("BULL", "BEAR", "MIXED")]
    agree = sum(1 for t in tfs if t["state"] == want)
    if rep["verdict"] != "GO":
        return "NONE"
    return "HIGH" if rep["warns"] == 0 and agree >= max(len(tfs) - 1, 3) else "MEDIUM" if rep["warns"] <= 1 else "LOW"


def index_call(index: str, d: Dict[str, Any], stances: Dict[str, Dict[str, Any]], plan: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """d is the research dossier (desk, deep, ...). stances: the three readiness reports keyed by label."""
    price = d["deep"]["price"]
    bull = next(v for k, v in stances.items() if k.startswith("bullish"))
    bear = next(v for k, v in stances.items() if k.startswith("bearish"))
    rng = next(v for k, v in stances.items() if k.startswith("range"))
    go = [(v, w) for v, w in ((bull, "UP"), (bear, "DOWN")) if v["verdict"] == "GO"]
    contracts = (plan or {}).get("contracts", {})
    base = {"instrument": index, "price": price, "levels": d["desk"].get("levels", {})}
    if go:
        # if both directions are GO (rare), prefer the one the desk bias supports
        rep, way = go[0] if len(go) == 1 else next(((v, w) for v, w in go if (w == "UP") == (d["desk"]["bias"] == "BULLISH")), go[0])
        kind = "CE" if way == "UP" else "PE"
        c = contracts.get(kind, {})
        trig = (plan or {}).get("call_trigger" if way == "UP" else "put_trigger", {})
        lv = d["desk"].get("levels", {})
        action = "BUY"
        what = f"BUY {index} {c.get('strike', '')} {'CALL' if way == 'UP' else 'PUT'}" + (f" around Rs {c['premium']} (model price)" if c.get("premium") else "")
        return {**base, "action": action, "direction": way, "headline": what, "alternative": f"{'BUY' if way == 'UP' else 'SELL'} {index} futures instead if you want the index itself (margin about Rs 2 lakh per lot)",
                "confidence": _confidence(rep, d["deep"], "BULL" if way == "UP" else "BEAR"),
                "entry": f"near {price:,.0f}", "invalidation": f"{'below' if way == 'UP' else 'above'} VWAP {lv.get('vwap', '-')}: the idea is wrong there, exit",
                "targets": trig.get("targets", []), "premium_stop": f"exit if the premium falls {int(35)}% from your fill", "contract": c,
                "why": [f"{ch['check']}: {ch['why']}" for ch in rep["checks"] if ch["status"] == "PASS"][:6],
                "cautions": [f"{ch['check']}: {ch['why']}" for ch in rep["checks"] if ch["status"] == "WARN"], "note": NOTE}
    # no GO: say WAIT, name the closest setup and exactly what blocks it
    cand = sorted(((bull, "bullish (call / long)"), (bear, "bearish (put / short)")), key=lambda x: (x[0]["fails"], x[0]["warns"]))[0]
    rep, lab = cand
    blockers = [f"{ch['check']}: {ch['why']}" for ch in rep["checks"] if ch["status"] == "FAIL"] or [f"{ch['check']}: {ch['why']}" for ch in rep["checks"] if ch["status"] == "WARN"]
    action = "WAIT"
    head = f"WAIT on {index}: closest setup is {lab}, but {rep['headline'].split(': ', 1)[1] if ': ' in rep['headline'] else 'it is not ready'}"
    return {**base, "action": action, "direction": None, "headline": head, "confidence": "NONE", "blockers": blockers,
            "what_would_change_it": "the listed blockers have to clear; the system re-checks every 30 seconds",
            "range_view": rng["verdict"], "note": NOTE}


def stock_calls(stocks: List[Dict[str, Any]], market_bias: str) -> List[Dict[str, Any]]:
    out = []
    for s in stocks:
        risk = abs(s["price"] - s["stop"])
        sign = 1 if s["side"] == "BUY" else -1
        checks = int(str(s.get("checks", "0/6")).split("/")[0])
        avoid = str(s.get("verdict", "")).startswith("AVOID")
        action = "AVOID" if avoid else s["side"] if checks >= 5 else "WATCH"
        out.append({"symbol": s["symbol"], "action": action, "price": s["price"], "entry": f"on a hold {'above' if sign > 0 else 'below'} {s['level']}",
                    "stop": s["stop"], "target_1": round(s["price"] + sign * 1.5 * risk, 2), "target_2": round(s["price"] + sign * 2.5 * risk, 2),
                    "risk_pct": s["risk_pct"], "setup_score": s["checks"], "news": f"{s['news_risk']} risk, sentiment {s['news_sentiment']:+d}",
                    "headlines": s.get("headlines", []), "reason": s["verdict"], "volume_vs_normal": s.get("rvol")})
    rank = {"BUY": 0, "SELL": 0, "WATCH": 1, "AVOID": 2}
    return sorted(out, key=lambda x: (rank[x["action"]], -int(x["setup_score"].split("/")[0])))

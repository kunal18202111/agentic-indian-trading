"""Deterministic command parser for the chat/voice assistant. No LLM: a trade command must never depend on a model's
mood. Unknown text -> intent 'unknown' (nothing is executed). Pure function, fully unit-tested."""
from __future__ import annotations

import re
from typing import Any, Dict, Optional

INDICES = {"NIFTY": "NIFTY", "NIFTY50": "NIFTY", "BANKNIFTY": "BANKNIFTY", "BANK NIFTY": "BANKNIFTY",
           "FINNIFTY": "FINNIFTY", "SENSEX": "SENSEX"}
_STOP = {"A", "AN", "THE", "IN", "ON", "AT", "FOR", "OPTION", "OPTIONS", "TRADE", "PAPER", "ME", "TAKE", "SHARES",
         "SHARE", "STOCK", "OF", "MY", "ALL", "POSITION", "POSITIONS", "NOW", "PLEASE", "CALL", "PUT"}


def _index(t: str) -> Optional[str]:
    u = t.upper()
    for k in sorted(INDICES, key=len, reverse=True):
        if re.search(rf"\b{k}\b", u):
            return INDICES[k]
    return None


def parse(text: str) -> Dict[str, Any]:
    t = " ".join((text or "").strip().split())
    u = t.upper()
    if not t:
        return {"intent": "unknown"}
    if re.search(r"\b(HELP|WHAT CAN YOU DO|COMMANDS)\b", u):
        return {"intent": "help"}
    if re.search(r"\b(RECOMMEND(ATION)?S?|ADVICE|ADVISE|WHAT SHOULD I (BUY|SELL|TRADE)|WHAT TO (BUY|SELL|TRADE)|ANY IDEAS?|SUGGEST)\b", u):
        return {"intent": "recommend"}
    if re.search(r"\b(PAUSE|HALT)\b.*\b(TRADING|ENTRIES|BOT|SYSTEM|EVERYTHING)\b|^(PAUSE|HALT)\b|\bSTOP (TRADING|NEW (TRADES|ENTRIES))\b", u):
        return {"intent": "pause"}
    if re.search(r"\b(KILL|EMERGENCY STOP)\b", u):
        return {"intent": "unsupported", "why": "use the red Kill button in the header; the assistant does not touch the kill switch"}
    if re.search(r"\b(GO LIVE|LIVE MODE|REAL MONEY)\b", u):
        return {"intent": "unsupported", "why": "going live needs the owner PIN, a typed phrase and the validation gate; the assistant cannot do it"}
    if re.search(r"\b(CLOSE|EXIT|SQUARE ?OFF|FLATTEN)\b.*\b(OPTION|OPTIONS|CALL|PUT)\b|\b(OPTION|OPTIONS)\b.*\b(CLOSE|EXIT|SQUARE ?OFF|FLATTEN)\b", u):
        idx = _index(t)
        return {"intent": "flatten_options", "index": idx if idx else None}
    m = re.search(r"\b(SELL|CLOSE|EXIT)\s+(?:MY\s+)?([A-Z&\-]{2,15})\b", u)
    if m and m.group(2) not in _STOP and not re.search(r"\b(OPTION|OPTIONS|CALL|PUT|CE|PE|LOTS?)\b", u) and m.group(2) not in INDICES:
        return {"intent": "sell", "symbol": m.group(2)}
    if re.search(r"\b(POSITIONS?|P&L|PNL|PROFIT|STATUS|HOW AM I DOING|PORTFOLIO)\b", u):
        return {"intent": "status"}
    if re.search(r"\b(OPTION|OPTIONS|CALL|PUT|CE|PE)\b", u) and re.search(r"\b(TAKE|BUY|SELL|SHORT|WRITE|ENTER|PLACE|OPEN|TRADE|GO LONG|ANALY[SZ]E|CHECK)\b", u):
        side = "SELL" if re.search(r"\b(SELL|SHORT|WRITE)\b", u) else "BUY"
        lots = re.search(r"\b(\d{1,2})\s+LOTS?\b", u)
        kind = "CE" if re.search(r"\b(CE|CALL|BULLISH|UP)\b", u) else "PE" if re.search(r"\b(PE|PUT|BEARISH|DOWN)\b", u) else None
        s = re.search(r"\b(\d{4,6})\b", u)
        return {"intent": "options_trade", "index": _index(t) or "NIFTY", "kind": kind, "side": side,
                "strike": float(s.group(1)) if s else None, "lots": int(lots.group(1)) if lots else None,
                "analyze_only": bool(re.search(r"\b(ANALY[SZ]E|CHECK|WHAT IF)\b", u))}
    m = re.search(r"\b(?:BUY|TAKE|PURCHASE)\s+(?:(\d{1,3})\s+)?(?:SHARES?\s+(?:OF\s+)?)?([A-Z&\-]{2,15})\b", u)
    if m and m.group(2) not in _STOP:
        q = re.search(r"\b(\d{1,3})\s+(?:SHARES?|QTY)\b", u)
        return {"intent": "equity_buy", "symbol": m.group(2), "qty": int(m.group(1) or (q.group(1) if q else 10))}
    return {"intent": "unknown"}

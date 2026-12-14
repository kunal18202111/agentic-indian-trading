"""Playbooks: named, ordered routines the single assistant agent can run (morning briefing, pre-trade check, portfolio review ...).
A playbook is plain data (id, title, trigger phrases, parameters, steps that name read-only tools), so you add your own by dropping a
JSON file into playbooks/. The agent picks the playbook whose triggers match the question, fills its parameters from the text, runs the
steps and returns structured sections plus a short spoken summary. Playbooks only call read-only tools; they cannot trade."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from .tools import TOOLS

BUILTIN: List[Dict[str, Any]] = [
    {"id": "morning_briefing", "title": "Morning briefing", "description": "Global cues, market bias, NIFTY and BANKNIFTY readiness, recommendations, and anything still open.",
     "triggers": [r"\bmorning\b.*\b(brief|briefing|routine|report)\b", r"\bbrief me\b", r"\b(market )?(briefing|brief)\b", r"\bstart (my|the) day\b", r"\bgood morning\b"],
     "steps": [{"tool": "market_overview"}, {"tool": "index_research", "args": {"index": "NIFTY"}}, {"tool": "index_research", "args": {"index": "BANKNIFTY"}},
               {"tool": "recommendations"}, {"tool": "positions"}, {"tool": "risk_status"}]},
    {"id": "pre_trade_check", "title": "Pre-trade check", "description": "Runs the full research checklist for one index and direction before you trade.",
     "triggers": [r"\b(is it|is this) (a )?(good|safe|ok|okay) (time|idea|trade)\b", r"\bshould i (go long|go short|buy|sell|short|trade)\b", r"\b(check|verify|validate)\b.*\b(before|trade|setup)\b",
                  r"\bpre[- ]?trade\b", r"\bcan i (buy|sell|short|trade|take)\b"],
     "params": {"index": "NIFTY", "direction": "UP"},
     "steps": [{"tool": "check_trade", "args": {"index": "{index}", "direction": "{direction}"}}, {"tool": "risk_status"}]},
    {"id": "portfolio_review", "title": "Portfolio review", "description": "Open positions, P&L today and how much risk is in use.",
     "triggers": [r"\b(portfolio|book)\b.*\b(review|summary|check)\b", r"\breview (my )?(portfolio|positions|book)\b", r"\bhow('s| is| are) (my )?(positions|portfolio|book|trades)\b"],
     "steps": [{"tool": "positions"}, {"tool": "pnl_today"}, {"tool": "risk_status"}]},
    {"id": "risk_check", "title": "Risk check", "description": "Trades used, loss limit, margin in use.",
     "triggers": [r"\brisk\b.*\b(check|status|left|remaining)\b", r"\bhow much (risk|margin|room)\b", r"\b(limits?|margin)\b.*\b(left|used|remaining|status)\b"],
     "steps": [{"tool": "risk_status"}, {"tool": "pnl_today"}]},
    {"id": "end_of_day_review", "title": "End-of-day review", "description": "What was traded today, the result, and what is still open.",
     "triggers": [r"\b(end of day|eod|day)\b.*\b(review|summary|report|recap)\b", r"\bhow did (i|we) do today\b", r"\btoday'?s? (trades|summary|recap|review)\b", r"\bwrap up\b"],
     "steps": [{"tool": "trade_log_today"}, {"tool": "pnl_today"}, {"tool": "positions"}, {"tool": "risk_status"}]},
    {"id": "why_wait", "title": "Why is the system waiting?", "description": "Explains what is blocking a trade and what would have to change.",
     "triggers": [r"\bwhy\b.*\b(wait\w*|not trading|no trade|not taking|blocked|no entry|skip\w*)\b", r"\bwhat('s| is) (blocking|stopping)\b", r"\bwhy (didn'?t|aren'?t|isn'?t) (you|it|we)\b"],
     "steps": [{"tool": "recommendations"}, {"tool": "index_research", "args": {"index": "NIFTY"}}, {"tool": "index_research", "args": {"index": "BANKNIFTY"}}]},
    {"id": "system_check", "title": "Is everything running?", "description": "Feed, runner, last cycle, kill switch, mode: the check to run from a call.",
     "triggers": [r"\b(system|health|everything|all)\b.*\b(ok|okay|fine|running|working|healthy|status)\b", r"\bare you (running|working|alive|ok)\b", r"\bhealth( check)?\b", r"\bis (the )?(system|bot|agent|backend|feed) (up|ok|okay|running|working)\b"],
     "steps": [{"tool": "system_health"}, {"tool": "positions"}, {"tool": "pnl_today"}]},
    {"id": "golive_readiness", "title": "Go-live readiness", "description": "Where the evidence for going live stands. Reports only; promotion stays with you.",
     "triggers": [r"\b(go|going) live\b.*\b(ready|readiness|status|when|evidence|check)\b", r"\bready (to|for) (go )?live\b", r"\blive (readiness|status|stage|gate)\b", r"\bwhen (can|do) (we|i) go live\b"],
     "steps": [{"tool": "golive_readiness"}]},
    {"id": "stock_view", "title": "Stock view", "description": "The checked call for one radar stock.", "params": {"symbol": ""},
     "triggers": [r"\b(price|view|analy[sz]e|analysis|outlook|call)\b.*\b(of|on|for)\b", r"\bhow is\b.*\b(doing|looking)\b", r"\bwhat about [a-z&\-]{2,15}\b", r"\bwhat do you think (of|about)\b"],
     "steps": [{"tool": "stock_view", "args": {"symbol": "{symbol}"}}]},
    {"id": "last_trade", "title": "Last trade review", "description": "Why the most recent trade ended the way it did.",
     "triggers": [r"\b(last|latest|previous|recent) trade\b", r"\bwhy did (it|that|the last (one|trade)|we|i) (lose|lost|win|won|exit|stop|close)\w*", r"\bwhat happened (to|with) (the|that|my) (last )?trade\b"],
     "steps": [{"tool": "last_trade"}, {"tool": "pnl_today"}]},
]


def load(extra_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Built-ins plus any user playbooks (*.json) in extra_dir. A bad file is skipped, never fatal."""
    out = [dict(p) for p in BUILTIN]
    if extra_dir and Path(extra_dir).is_dir():
        for f in sorted(Path(extra_dir).glob("*.json")):
            try:
                p = json.loads(f.read_text())
                if validate(p) is None:
                    out = [x for x in out if x["id"] != p["id"]] + [p]
            except Exception:
                continue
    return out


def validate(p: Dict[str, Any]) -> Optional[str]:
    for k in ("id", "title", "triggers", "steps"):
        if k not in p:
            return f"missing '{k}'"
    if not re.fullmatch(r"[a-z0-9_]{2,40}", str(p["id"])):
        return "id must be lowercase letters, digits, underscore"
    for s in p["steps"]:
        if s.get("tool") not in TOOLS:
            return f"unknown tool '{s.get('tool')}' (allowed: {', '.join(TOOLS)})"
    for t in p["triggers"]:
        re.compile(t)
    return None


def extract_params(text: str, defaults: Dict[str, Any]) -> Dict[str, Any]:
    u = text.upper()
    out = dict(defaults or {})
    if "index" in out:
        out["index"] = "BANKNIFTY" if re.search(r"BANK ?NIFTY|NIFTY BANK", u) else "NIFTY"
    if "direction" in out:
        sell = bool(re.search(r"\b(SELL|SHORT|WRITE)\b", u)); buy = bool(re.search(r"\b(BUY|LONG)\b", u))
        call, put = bool(re.search(r"\b(CALL|CE)\b", u)), bool(re.search(r"\b(PUT|PE)\b", u))
        if put and not call:                       # long put = bearish, SHORT (written) put = bullish
            out["direction"] = "UP" if sell else "DOWN"
        elif call and not put:                     # long call = bullish, written call = bearish
            out["direction"] = "DOWN" if sell else "UP"
        elif re.search(r"\b(BEARISH|DOWN)\b", u) or (sell and not buy):
            out["direction"] = "DOWN"
        elif re.search(r"\b(BULLISH|UP)\b", u) or buy:
            out["direction"] = "UP"
    if "symbol" in out:
        m = re.search(r"\b(?:of|on|for|about|analy[sz]e|view|price)\s+(?:the\s+)?([A-Za-z&\-]{2,15})\b", text)
        words = [w for w in re.findall(r"[A-Za-z&\-]{2,15}", text) if w.upper() not in _NOT_SYMBOL]
        cand = (m.group(1).upper() if m and m.group(1).upper() not in _NOT_SYMBOL else (words[-1].upper() if words else ""))
        out["symbol"] = cand
    return out


_NOT_SYMBOL = {"THE", "OF", "ON", "FOR", "ABOUT", "WHAT", "HOW", "IS", "DOING", "LOOKING", "PRICE", "VIEW", "ANALYSE", "ANALYZE", "ANALYSIS", "OUTLOOK", "CALL", "DO", "YOU", "THINK",
               "STOCK", "SHARE", "AND", "TODAY", "NOW", "PLEASE", "ME", "MY", "A", "AN", "IT", "TELL", "GIVE", "SHOW"}


def match(text: str, playbooks: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    t = text.lower()
    best, score = None, 0
    for p in playbooks:
        hits = sum(1 for g in p["triggers"] if re.search(g, t))
        if hits > score:
            best, score = p, hits
    return best


def _fill(args: Dict[str, Any], params: Dict[str, Any]) -> Dict[str, Any]:
    return {k: (v.format(**params) if isinstance(v, str) else v) for k, v in (args or {}).items()}


def run(pb: Dict[str, Any], ctx: Dict[str, Any], params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    params = {**(pb.get("params") or {}), **(params or {})}
    sections: List[Dict[str, Any]] = []
    for step in pb["steps"]:
        try:
            r = TOOLS[step["tool"]](ctx, _fill(step.get("args", {}), params))
            sections.append({"title": r["title"], "lines": r["lines"], "ok": True})
        except Exception as e:                       # one failing source must not hide the rest
            sections.append({"title": step["tool"], "lines": [f"unavailable right now ({type(e).__name__})"], "ok": False})
    speech = " ".join(s["lines"][0] for s in sections if s["ok"] and s["lines"])[:420]
    return {"playbook": pb["id"], "title": pb["title"], "params": params, "sections": sections, "speech": speech,
            "reply": f"{pb['title']}: " + " | ".join(s["lines"][0] for s in sections if s["ok"] and s["lines"])}

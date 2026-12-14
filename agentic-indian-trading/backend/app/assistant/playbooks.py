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
    return out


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

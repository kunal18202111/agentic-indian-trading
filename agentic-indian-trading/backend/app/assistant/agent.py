"""The assistant agent: ONE agent, many playbooks. It matches a question to a playbook and runs it; for open questions it can ask the
optional LLM (local Ollama / Anthropic, if configured) to answer from a read-only context snapshot. The LLM has no tools and cannot trade:
trade commands still go through the guarded chat/ticket handlers. Without an LLM it falls back to the closest playbook or the playbook list."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import playbooks as PB

SYSTEM = ("You are the assistant inside a personal NSE paper-trading dashboard. Answer ONLY from the context given. Be concise (under 120 words), "
          "plain language, no hype. If the context does not contain the answer, say so. You cannot place trades. Do not invent prices or news. "
          "This is a rules-based system whose calls can be wrong; never promise profit. If the question is not about trading, markets or this dashboard, "
          "reply exactly: I only help with trading and this dashboard.")


TOPIC = re.compile(r"nifty|sensex|bank|stock|share|option|future|call|put|trade|trading|position|p&l|pnl|profit|loss|risk|margin|desk|bias|vix|news|market|"
                   r"recommend|signal|strategy|stop|target|expiry|premium|order|paper|limit|capital|global|us market|crude|rupee|dollar", re.I)


class AssistantAgent:
    def __init__(self, ctx: Dict[str, Callable], llm: Any = None, playbook_dir: Optional[Path] = None):
        self.ctx, self.llm, self.dir = ctx, llm, playbook_dir
        self.last: Optional[Dict[str, Any]] = None          # last playbook + params: lets "and banknifty?" mean "the same thing for BANKNIFTY"
        self.turns: List[tuple] = []                         # recent (question, answer) pairs shown to the LLM so follow-ups make sense

    def playbooks(self) -> List[Dict[str, Any]]:
        return PB.load(self.dir)

    def listing(self) -> List[Dict[str, Any]]:
        return [{"id": p["id"], "title": p["title"], "description": p.get("description", ""), "params": p.get("params", {}), "custom": p not in PB.BUILTIN} for p in self.playbooks()]

    def run_id(self, pid: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        pb = next((p for p in self.playbooks() if p["id"] == pid), None)
        if pb is None:
            return {"ok": False, "reply": f"No playbook called '{pid}'. Available: {', '.join(p['id'] for p in self.playbooks())}."}
        return {"ok": True, **PB.run(pb, self.ctx, params)}

    def _context_blob(self) -> str:
        parts = []
        for name in ("market_overview", "recommendations", "positions", "risk_status", "pnl_today"):
            try:
                r = PB.TOOLS[name](self.ctx, {})
                parts.append(f"[{r['title']}] " + " ".join(r["lines"]))
            except Exception:
                continue
        return "\n".join(parts)[:3500]

    FOLLOW = re.compile(r"^\s*(and|what about|how about|same (for|with)|also|now|then|try|ok(ay)?,?\s+(and|what about))\b|\b(too|instead|as well)\??\s*$", re.I)

    def _remember(self, q: str, out: Dict[str, Any]) -> Dict[str, Any]:
        self.turns = (self.turns + [(q[:300], (out.get("reply") or "")[:500])])[-6:]
        if out.get("playbook"):
            self.last = {"id": out["playbook"], "params": out.get("params") or {}}
        return out

    def _follow_up(self, text: str) -> Optional[Dict[str, Any]]:
        """A short follow-up ("and banknifty?", "what about the put?") re-runs the previous playbook with the changed parameters."""
        if not self.last or len(text.split()) > 8 or not self.FOLLOW.search(text):
            return None
        pb = next((p for p in self.playbooks() if p["id"] == self.last["id"]), None)
        if pb is None or not pb.get("params"):
            return None
        new = PB.extract_params(text, pb["params"])
        merged = dict(self.last["params"])
        for k, v in new.items():
            if v and v != pb["params"].get(k):          # only what the follow-up actually changed
                merged[k] = v
        if "direction" in merged and re.search(r"\b(put|short|bearish|down)\b", text, re.I) and "direction" not in new:
            merged["direction"] = "DOWN"
        return {"ok": True, **PB.run(pb, self.ctx, merged)}

    def handle(self, text: str) -> Optional[Dict[str, Any]]:
        pbs = self.playbooks()
        pb = PB.match(text, pbs)
        names_index = bool(re.search(r"nifty|sensex", text, re.I))
        if pb is None or (names_index and self.last and "index" in (self.last["params"] or {}) and pb["id"] == "stock_view"):
            fu = self._follow_up(text)
            if fu:
                return self._remember(text, fu)
        if pb:
            return self._remember(text, {"ok": True, **PB.run(pb, self.ctx, PB.extract_params(text, pb.get("params") or {}))})
        complete = getattr(self.llm, "complete", None)
        if complete and TOPIC.search(text):              # off-topic chatter is not sent to the model
            hist = "".join(f"User: {q}\nAssistant: {a}\n" for q, a in self.turns[-4:])
            try:
                ans = complete(f"Context:\n{self._context_blob()}\n\n" + (f"Conversation so far:\n{hist}\n" if hist else "") + f"Question: {text}", system=SYSTEM, max_tokens=300)
            except Exception:
                ans = None
            if ans:
                return self._remember(text, {"ok": True, "playbook": None, "title": "Answer", "sections": [], "speech": ans[:420], "reply": ans.strip(), "source": "llm"})
        return None

    def fallback_reply(self) -> str:
        return ("I can run these playbooks: " + "; ".join(f"{p['title']}" for p in self.playbooks()) +
                ". Try \"morning briefing\", \"review my portfolio\", \"risk check\", \"is it a good time to buy NIFTY call\" or \"why are we waiting\". "
                "Trade commands: \"buy NIFTY call\", \"sell RELIANCE\", \"close options\".")

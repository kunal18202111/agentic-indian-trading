"""In-context examples from the owner's labelled data. Retrieval is plain token overlap (no embedding model needed, deterministic, fast)."""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List

_TOK = re.compile(r"[a-z]{3,}")


def _toks(s: str) -> set:
    return set(_TOK.findall(s.lower()))


class FewShotBank:
    def __init__(self, examples: List[Dict[str, Any]], k: int = 3, max_chars: int = 400):
        self.examples, self.k, self.max_chars = examples, k, max_chars
        self._t = [_toks(e["text"]) for e in examples]

    def select(self, text: str) -> List[Dict[str, Any]]:
        q = _toks(text)
        if not q or not self.examples:
            return []
        scored = sorted(((len(q & t) / (len(q | t) or 1), i) for i, t in enumerate(self._t)), reverse=True)
        picked, seen_types = [], set()
        for sc, i in scored:                                   # most similar first, but spread across event types
            if sc <= 0 or len(picked) >= self.k:
                break
            key = tuple(sorted(self.examples[i].get("expected_types", [])))
            if key in seen_types and len(scored) > self.k:
                continue
            seen_types.add(key)
            picked.append(self.examples[i])
        return picked

    def block(self, text: str) -> str:
        """Prompt prefix. The example text is data from the owner's own labelled set, never from the item being scored."""
        shots = self.select(text)
        if not shots:
            return ""
        lines = ["Labelled examples from this desk (follow their severity calibration):"]
        for e in shots:
            evs = [{"event_type": t, "severity": {"VETO": 3, "FLAG": 2, "NONE": 0}.get(e["expected_action"], 1), "direction": "UNKNOWN",
                    "confidence": 0.9, "evidence_quote": e["text"][:120]} for t in e.get("expected_types", [])]
            lines.append(f"Example <text>{e['text'][: self.max_chars].replace('<', ' ')}</text>\nExample reply: {json.dumps(evs)}")
        lines.append("Your reply must be only the JSON list for the real item below: start with [ and end with ], no arrow, label or prose.")
        return "\n".join(lines) + "\n\n"

"""AI Analyst: a local open-source reasoning model (Qwen3.6 / gpt-oss via Ollama) reviews every trade the RULES propose.

Authority is deliberately one-sided:
  * it can APPROVE, REDUCE (size multiplier 0.25-1.0) or REJECT a rule-generated proposal;
  * it can never create a trade, change entry/stop/target, raise size, change the mode, or override the RiskEngine;
  * its output is strict JSON, validated and clamped here; anything malformed counts as "no review".

Modes (TradingConfig.llm_mode):
  off    - not called.
  shadow - called and recorded, but has NO effect on trades. Use this for the first part of the paper trial: afterwards the paper-trial
           report compares the P&L of trades the AI approved vs the trades it would have rejected, which tells you whether it adds value.
  gate   - a REJECT (or an APPROVE below `llm_min_confidence`) turns the proposal into NO_TRADE; REDUCE scales the quantity down.
If the model is down or too slow: `llm_fail_mode` = "rules" (trade on the rules alone) or "block" (no trade without a review).

Every review is stored (LLMReviewRow) with the full input, output, model and latency, so decisions are auditable and replayable."""
from __future__ import annotations

import json
import logging
import math
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from .llm import LLM

log = logging.getLogger("llm_analyst")

VERDICTS = ("APPROVE", "REDUCE", "REJECT")

SYSTEM = """You are the senior risk analyst of an intraday trading desk on the Indian stock market (NSE).
A deterministic rules engine has already proposed ONE trade. Your job is to challenge it before money is committed.

Your authority is limited. You may only:
  APPROVE - the setup is coherent and the evidence supports it,
  REDUCE  - acceptable but with a real concern; give size_multiplier between 0.25 and 0.9,
  REJECT  - the evidence contradicts the trade or the risk is not worth it.
You cannot change the entry, stop or target, you cannot propose a different trade, and you cannot increase size.

How to reason (think step by step, then answer):
1. Trend alignment: do the 5m signal, the 10m/15m charts, VWAP and the EMA stack agree with the trade direction?
2. Momentum and participation: ADX, RSI (overbought/oversold), MACD histogram, relative volume. Is the move real or thin?
3. Location: distance to support/resistance and to the day's high/low. Is the target realistically reachable before resistance?
4. Market context: index direction, breadth, regime, sector strength. Is the trade fighting the market?
5. News and events: any verified negative/positive news, results, regulatory items. Unknown news is NOT a reason to approve.
6. Time of day and costs: late-session entries, small stop distance vs costs, reward:risk.
7. Track record: the strategy's backtest/paper statistics. A strategy with negative expectancy deserves extra scepticism.
Be calibrated. Most proposals are marginal; REJECT is a normal answer. Do not invent facts that are not in the input.

Reply with ONLY one JSON object, no markdown, no text outside it:
{"verdict": "APPROVE|REDUCE|REJECT", "confidence": <0-100 integer: how sure you are of your verdict>,
 "size_multiplier": <0.25-1.0>, "reasons_for": ["..."], "reasons_against": ["..."],
 "risk_flags": ["..."], "summary": "<one sentence>"}"""


@dataclass
class LLMReview:
    ok: bool
    verdict: str = "NONE"
    confidence: float = 0.0
    size_multiplier: float = 1.0
    reasons_for: List[str] = field(default_factory=list)
    reasons_against: List[str] = field(default_factory=list)
    risk_flags: List[str] = field(default_factory=list)
    summary: str = ""
    model: str = ""
    latency_ms: int = 0
    error: Optional[str] = None
    raw: str = ""

    def public(self) -> Dict[str, Any]:
        d = asdict(self)
        d.pop("raw", None)
        return d


_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)


def _strs(v: Any, n: int = 6) -> List[str]:
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list):
        return []
    return [str(x)[:240] for x in v if str(x).strip()][:n]


def parse_review(text: Optional[str], model: str = "", latency_ms: int = 0) -> LLMReview:
    """Model text -> validated LLMReview. Tolerates <think> blocks, code fences and prose around the JSON. Never raises."""
    if not text:
        return LLMReview(False, model=model, latency_ms=latency_ms, error="empty response")
    raw = text
    t = _THINK.sub("", text).strip()
    t = re.sub(r"^```(?:json)?|```$", "", t, flags=re.M).strip()
    obj = None
    try:
        obj = json.loads(t)
    except Exception:
        # take the LAST balanced {...} block (reasoning models sometimes echo the schema first)
        depth, start, blocks = 0, None, []
        for i, ch in enumerate(t):
            if ch == "{":
                if depth == 0:
                    start = i
                depth += 1
            elif ch == "}" and depth:
                depth -= 1
                if depth == 0 and start is not None:
                    blocks.append(t[start:i + 1])
        for b in reversed(blocks):
            try:
                obj = json.loads(b)
                break
            except Exception:
                continue
    if not isinstance(obj, dict):
        return LLMReview(False, model=model, latency_ms=latency_ms, error="no JSON object in response", raw=raw[:2000])
    verdict = str(obj.get("verdict", "")).strip().upper()
    if verdict not in VERDICTS:
        return LLMReview(False, model=model, latency_ms=latency_ms, error=f"invalid verdict {verdict!r}", raw=raw[:2000])
    try:
        conf = float(obj.get("confidence", 0))
        conf = conf * 100 if 0 < conf <= 1 else conf
    except (TypeError, ValueError):
        conf = 0.0
    conf = max(0.0, min(100.0, conf if math.isfinite(conf) else 0.0))
    try:
        mult = float(obj.get("size_multiplier", 1.0))
    except (TypeError, ValueError):
        mult = 1.0
    mult = 1.0 if not math.isfinite(mult) else max(0.25, min(1.0, mult))        # can only shrink, never grow
    if verdict == "APPROVE":
        mult = 1.0
    elif verdict == "REDUCE":
        mult = min(mult, 0.9)
    else:
        mult = 0.0
    return LLMReview(True, verdict, round(conf, 1), round(mult, 2), _strs(obj.get("reasons_for")), _strs(obj.get("reasons_against")),
                     _strs(obj.get("risk_flags")), str(obj.get("summary", ""))[:300], model, latency_ms, None, raw[:2000])


def _r(x: Any, n: int = 2) -> Any:
    try:
        f = float(x)
        return round(f, n) if math.isfinite(f) else None
    except (TypeError, ValueError):
        return x


def build_context(g, c, ctx, tech: Dict[str, Any], news: Dict[str, Any], mtf: Optional[Dict[str, Any]], validation: Optional[dict],
                  rule_score: float, now: datetime, portfolio: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Everything the analyst may look at, as plain JSON. Only facts the system has; nothing is inferred here."""
    df = getattr(c, "df", None)
    day: Dict[str, Any] = {}
    try:
        today = df[df.index.date == df.index[-1].date()]
        day = {"open": _r(today["open"].iloc[0]), "high": _r(today["high"].max()), "low": _r(today["low"].min()),
               "last_close": _r(today["close"].iloc[-1]), "bars_today": int(len(today)),
               "last_6_closes": [_r(x) for x in today["close"].iloc[-6:].tolist()]}
    except Exception:
        pass
    risk = abs(g.entry - g.stop)
    return {
        "time_ist": now.strftime("%Y-%m-%d %H:%M"),
        "proposal": {"symbol": g.symbol, "side": g.side, "strategy": g.strategy, "entry": _r(g.entry), "stop": _r(g.stop),
                     "target": _r(g.target), "reward_risk": _r(g.rr), "stop_distance_pct": _r(risk / g.entry * 100 if g.entry else None, 3),
                     "rule_reasons": list(getattr(g, "reasons", []))[:8], "rule_score_0_100": _r(rule_score, 1)},
        "stock": {"sector": getattr(c, "sector", None), "relative_volume": _r(getattr(c, "rvol", None)),
                  "avg_turnover_cr": _r(getattr(c, "avg_turnover_cr", None), 1), "today": day},
        "technicals_5m": {k: tech.get(k) for k in ("trend", "rsi", "adx", "macd_hist", "vwap", "ema9", "ema20", "ema50", "supertrend",
                                                    "bb_pos", "rvol", "breakout", "breakdown", "momentum_pct", "patterns", "support",
                                                    "resistance") if k in tech},
        "multi_timeframe": {"passed": mtf.get("passed"), "lines": mtf.get("lines", [])[:6], "fails": mtf.get("fails", [])[:6]} if mtf else None,
        "market": {"regime": getattr(ctx, "regime", None), "nifty_change_pct": _r(getattr(ctx, "index_change_pct", None)),
                   "breadth_advancing_pct": _r((getattr(ctx, "breadth", None) or 0) * 100, 0), "volatility": getattr(ctx, "volatility", None),
                   "strong_sectors": list(getattr(ctx, "strong_sectors", []) or [])[:6],
                   "weak_sectors": list(getattr(ctx, "weak_sectors", []) or [])[:6], "notes": list(getattr(ctx, "notes", []) or [])[:4]},
        "news": {"available": bool(news.get("ok")), "risk": news.get("risk"), "sentiment": news.get("sentiment"),
                 "headlines": [str(h.get("title", h))[:160] if isinstance(h, dict) else str(h)[:160] for h in (news.get("items") or news.get("headlines") or [])][:6]},
        "strategy_track_record": validation,
        "portfolio": portfolio,
    }


class LLMAnalyst:
    name = "ai_analyst"

    def __init__(self, llm: LLM, model_name: str = "", timeout_s: float = 45.0):
        self.llm, self.model_name, self.timeout_s = llm, model_name, timeout_s
        self.last: Optional[LLMReview] = None
        self.calls = self.failures = 0
        self.total_ms = 0

    @property
    def available(self) -> bool:
        return hasattr(self.llm, "complete")

    def review(self, context: Dict[str, Any], timeout_s: Optional[float] = None) -> LLMReview:
        if not self.available:
            return LLMReview(False, model=self.model_name, error="no LLM configured (LLM_PROVIDER=none)")
        prompt = "Review this proposed trade. Input JSON:\n" + json.dumps(context, default=str, separators=(",", ":"))
        t0 = time.monotonic()
        try:
            text = self.llm.complete(prompt, system=SYSTEM, max_tokens=2500, json_mode=True, timeout_s=timeout_s or self.timeout_s, name="analyst_review")   # type: ignore[attr-defined]
        except TypeError:                                     # an LLM implementation without the newer keyword arguments
            text = self.llm.complete(prompt, system=SYSTEM)  # type: ignore[attr-defined]
        except Exception as e:
            text = None
            log.warning("analyst call failed: %s", e)
        ms = int((time.monotonic() - t0) * 1000)
        rv = parse_review(text, self.model_name, ms)
        if not rv.ok and text is None:
            rv.error = getattr(self.llm, "last_error", None) or rv.error
        self.calls += 1
        self.failures += 0 if rv.ok else 1
        self.total_ms += ms
        self.last = rv
        return rv

    def info(self) -> Dict[str, Any]:
        return {"model": self.model_name, "available": self.available, "calls": self.calls, "failures": self.failures,
                "avg_latency_ms": int(self.total_ms / self.calls) if self.calls else None,
                "last": self.last.public() if self.last else None,
                "last_error": getattr(self.llm, "last_error", None)}

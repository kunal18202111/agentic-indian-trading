"""LLM provider abstraction. The LLM may only EXPLAIN or classify/extract text. It has no tool access, cannot change the
mode, cannot place orders and cannot override a risk rejection. Default is the Null provider (deterministic text).
Providers: Anthropic (key) or any OpenAI-compatible server (Ollama/vLLM) - default model gpt-oss, run LOCALLY so no market or account text leaves the machine."""
from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from typing import Callable, Optional

log = logging.getLogger("llm")


# JSON schema the AI analyst must answer in (Ollama enforces it with constrained decoding).
REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["APPROVE", "REDUCE", "REJECT"]},
        "confidence": {"type": "number"},
        "size_multiplier": {"type": "number"},
        "reasons_for": {"type": "array", "items": {"type": "string"}},
        "reasons_against": {"type": "array", "items": {"type": "string"}},
        "risk_flags": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
    },
    "required": ["verdict", "confidence", "size_multiplier", "reasons_for", "reasons_against", "risk_flags", "summary"],
}


class LLM(ABC):
    @abstractmethod
    def explain(self, prompt: str) -> Optional[str]: ...


class NullLLM(LLM):
    def explain(self, prompt: str) -> Optional[str]:
        return None


class AnthropicLLM(LLM):
    def __init__(self, api_key: str, model: str):
        import anthropic
        self.client, self.model = anthropic.Anthropic(api_key=api_key), model

    def explain(self, prompt: str) -> Optional[str]:
        try:
            r = self.client.messages.create(model=self.model, max_tokens=200, messages=[{
                "role": "user", "content": "In 2 sentences, explain this trade setup for a trading journal. "
                                           "Do not give advice or predictions.\n" + prompt}])
            return r.content[0].text.strip()
        except Exception:
            return None

    def complete(self, prompt: str, system: str = "", max_tokens: int = 600, json_mode: bool = False,
                 timeout_s: Optional[float] = None) -> Optional[str]:
        try:
            kw = {"system": system} if system else {}
            if timeout_s:
                kw["timeout"] = timeout_s
            r = self.client.messages.create(model=self.model, max_tokens=max_tokens, messages=[{"role": "user", "content": prompt}], **kw)
            return r.content[0].text.strip()
        except Exception:
            return None


class OpenAICompatLLM(LLM):
    """Chat-completions client for Ollama / vLLM / OpenAI-style servers (gpt-oss by default). Never raises; after a failure it stays quiet for
    `cooldown_s` so a dead or loading model server cannot slow the trading cycle (a 20B model cold-starts in tens of seconds)."""

    def __init__(self, base_url: str, model: str, effort: str = "low", timeout_s: float = 25.0, cooldown_s: float = 60.0,
                 post: Optional[Callable[..., dict]] = None, clock: Callable[[], float] = time.monotonic):
        self.url, self.model, self.effort, self.timeout, self.cooldown = base_url.rstrip("/") + "/chat/completions", model, effort, timeout_s, cooldown_s
        self._post, self._clock, self._quiet_until = post or self._http_post, clock, 0.0
        self._custom_post = post is not None
        self.last_error: Optional[str] = None
        self.last_thinking: str = ""

    def _http_post(self, url: str, payload: dict, timeout: float) -> dict:
        import httpx
        r = httpx.post(url, json=payload, timeout=timeout)
        r.raise_for_status()
        return r.json()

    @property
    def native_ollama(self) -> bool:
        """Ollama's own /api/chat supports bounded thinking (`think`) and JSON-schema constrained output; the /v1 shim does not."""
        return ":11434" in self.url or "ollama" in self.url.lower()

    def complete(self, prompt: str, system: str = "", max_tokens: int = 600, json_mode: bool = False,
                 timeout_s: Optional[float] = None, name: str = "llm") -> Optional[str]:
        """Traced wrapper: Prometheus counters/latency always, Langfuse generation when configured. Never raises."""
        t0 = time.perf_counter()
        out = self._complete(prompt, system, max_tokens, json_mode, timeout_s)
        dt = time.perf_counter() - t0
        outcome = "ok" if out else ("cooldown" if dt < 0.001 else "error")
        try:
            from ..monitoring import metrics as _m
            from ..monitoring.langfuse_trace import tracer
            if outcome != "cooldown":
                _m.observe_llm(outcome, dt, self.model)
                tracer.generation(name, self.model, prompt, system, out, dt, outcome if outcome == "ok" else (self.last_error or outcome),
                                  {"json_mode": json_mode, "max_tokens": max_tokens})
        except Exception:
            log.debug("llm observability failed", exc_info=True)
        return out

    def _complete(self, prompt: str, system: str = "", max_tokens: int = 600, json_mode: bool = False,
                  timeout_s: Optional[float] = None) -> Optional[str]:
        if self._clock() < self._quiet_until:
            return None
        msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        timeout = timeout_s or self.timeout
        try:
            if self.native_ollama and not self._custom_post:
                return self._complete_ollama(msgs, max_tokens, json_mode, timeout)
            body = {"model": self.model, "messages": msgs, "temperature": 0, "max_tokens": max_tokens, "stream": False}
            if "gpt-oss" in self.model.lower():            # only reasoning models accept this; Ollama returns an error for others (e.g. mistral)
                body["reasoning_effort"] = self.effort
            if json_mode:
                body["response_format"] = {"type": "json_object"}
            d = self._post(self.url, body, timeout)
            self.last_error = None
            msg = d["choices"][0]["message"]
            txt = (msg.get("content") or "").strip()
            return txt or None
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {str(e)[:120]}"
            self._quiet_until = self._clock() + self.cooldown
            log.warning("llm unavailable (%s): %s", self.model, self.last_error)
            return None

    def _complete_ollama(self, msgs, max_tokens: int, json_mode: bool, timeout: float) -> Optional[str]:
        import httpx
        base = self.url.split("/v1/")[0].rstrip("/")
        think: object = False
        m = self.model.lower()
        if not json_mode:
            pass                                                                    # short journal text: no thinking needed
        elif "gpt-oss" in m:
            think = self.effort if self.effort in ("low", "medium", "high") else "low"        # gpt-oss takes a level, not a bool
        elif any(k in m for k in ("qwen3", "deepseek-r1", "magistral", "phi4-reasoning", "gemma4", "glm")):
            think = self.effort != "off"                                                      # bounded by num_predict below
        body = {"model": self.model, "messages": msgs, "stream": False, "think": think,
                "options": {"temperature": 0, "num_predict": max_tokens}, "keep_alive": "30m"}
        if json_mode:
            body["format"] = REVIEW_SCHEMA
        r = httpx.post(base + "/api/chat", json=body, timeout=timeout)
        if r.status_code == 400 and "think" in r.text.lower():                    # model without thinking support: retry plainly
            body.pop("think", None)
            r = httpx.post(base + "/api/chat", json=body, timeout=timeout)
        r.raise_for_status()
        msg = (r.json() or {}).get("message") or {}
        self.last_error = None
        self.last_thinking = (msg.get("thinking") or "")[:4000]
        txt = (msg.get("content") or "").strip()
        return txt or None

    def explain(self, prompt: str) -> Optional[str]:
        return self.complete("In 2 sentences, explain this trade setup for a trading journal. Do not give advice or predictions.\n" + prompt,
                             max_tokens=300)


def make_llm(api_key: Optional[str], model: str, provider: str = "", base_url: str = "", oss_model: str = "gpt-oss:20b",
             effort: str = "low", timeout_s: float = 25.0) -> LLM:
    p = (provider or ("anthropic" if api_key else "none")).lower()
    if p == "openai_compat":
        return OpenAICompatLLM(base_url or "http://127.0.0.1:11434/v1", oss_model, effort, timeout_s)
    if p == "anthropic" and api_key:
        try:
            return AnthropicLLM(api_key, model)
        except Exception:
            return NullLLM()
    return NullLLM()

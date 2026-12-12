"""LLM provider abstraction. The LLM may only EXPLAIN or classify/extract text. It has no tool access, cannot change the
mode, cannot place orders and cannot override a risk rejection. Default is the Null provider (deterministic text).
Providers: Anthropic (key) or any OpenAI-compatible server (Ollama/vLLM) - default model gpt-oss, run LOCALLY so no market or account text leaves the machine."""
from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from typing import Callable, Optional

log = logging.getLogger("llm")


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


class OpenAICompatLLM(LLM):
    """Chat-completions client for Ollama / vLLM / OpenAI-style servers (gpt-oss by default). Never raises; after a failure it stays quiet for
    `cooldown_s` so a dead or loading model server cannot slow the trading cycle (a 20B model cold-starts in tens of seconds)."""

    def __init__(self, base_url: str, model: str, effort: str = "low", timeout_s: float = 25.0, cooldown_s: float = 60.0,
                 post: Optional[Callable[..., dict]] = None, clock: Callable[[], float] = time.monotonic):
        self.url, self.model, self.effort, self.timeout, self.cooldown = base_url.rstrip("/") + "/chat/completions", model, effort, timeout_s, cooldown_s
        self._post, self._clock, self._quiet_until = post or self._http_post, clock, 0.0
        self.last_error: Optional[str] = None

    def _http_post(self, url: str, payload: dict, timeout: float) -> dict:
        import httpx
        r = httpx.post(url, json=payload, timeout=timeout)
        r.raise_for_status()
        return r.json()

    def complete(self, prompt: str, system: str = "", max_tokens: int = 600) -> Optional[str]:
        if self._clock() < self._quiet_until:
            return None
        msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        try:
            body = {"model": self.model, "messages": msgs, "temperature": 0, "max_tokens": max_tokens, "stream": False}
            if "gpt-oss" in self.model.lower():            # only reasoning models accept this; Ollama returns an error for others (e.g. mistral)
                body["reasoning_effort"] = self.effort
            d = self._post(self.url, body, self.timeout)
            self.last_error = None
            txt = (d["choices"][0]["message"].get("content") or "").strip()
            return txt or None
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {str(e)[:120]}"
            self._quiet_until = self._clock() + self.cooldown
            log.warning("llm unavailable (%s): %s", self.model, self.last_error)
            return None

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

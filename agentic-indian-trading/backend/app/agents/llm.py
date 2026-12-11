"""LLM provider abstraction. The LLM may only EXPLAIN or classify text. It has no tool access, cannot change the
mode, cannot place orders and cannot override a risk rejection. Default is the Null provider (deterministic text)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional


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


def make_llm(api_key: Optional[str], model: str) -> LLM:
    if not api_key:
        return NullLLM()
    try:
        return AnthropicLLM(api_key, model)
    except Exception:
        return NullLLM()

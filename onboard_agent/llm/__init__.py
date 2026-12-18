"""LLM provider abstraction.

Providers speak plain HTTPS through httpx so the agent has no vendor SDK
lock-in and can be pointed at a customer's own gateway (Azure OpenAI,
Bedrock proxy, vLLM) by changing a base URL.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Protocol

import httpx

# USD per million tokens (input, output). Override with ONBOARD_PRICE_IN / ONBOARD_PRICE_OUT.
DEFAULT_PRICES = {"anthropic": (3.0, 15.0), "openai": (0.4, 1.6)}


@dataclass
class Usage:
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0

    @property
    def cost_usd(self) -> float:
        p_in, p_out = DEFAULT_PRICES.get(self.provider, (0.0, 0.0))
        p_in = float(os.getenv("ONBOARD_PRICE_IN", p_in))
        p_out = float(os.getenv("ONBOARD_PRICE_OUT", p_out))
        return (self.input_tokens * p_in + self.output_tokens * p_out) / 1_000_000


@dataclass
class UsageLog:
    calls: list[Usage] = field(default_factory=list)

    def add(self, u: Usage) -> None:
        self.calls.append(u)

    def summary(self) -> dict:
        return {
            "calls": len(self.calls),
            "input_tokens": sum(c.input_tokens for c in self.calls),
            "output_tokens": sum(c.output_tokens for c in self.calls),
            "cost_usd": round(sum(c.cost_usd for c in self.calls), 5),
            "latency_ms": round(sum(c.latency_ms for c in self.calls), 1),
        }


class LLMError(RuntimeError):
    pass


class Provider(Protocol):
    name: str

    def complete_json(self, system: str, user: str) -> tuple[dict, Usage]: ...


def extract_json(text: str) -> dict:
    """Pull the first JSON object out of a model response (tolerates code fences and prose)."""
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    candidate = fenced.group(1) if fenced else text
    start = candidate.find("{")
    if start < 0:
        raise LLMError("no JSON object in model response")
    depth = 0
    for i, ch in enumerate(candidate[start:], start):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(candidate[start : i + 1])
    raise LLMError("unterminated JSON object in model response")


def _post_with_retry(url: str, headers: dict, payload: dict, timeout: float = 60.0, retries: int = 3) -> dict:
    delay = 1.0
    last: Exception | None = None
    for _ in range(retries):
        try:
            r = httpx.post(url, headers=headers, json=payload, timeout=timeout)
            if r.status_code in {429, 500, 502, 503, 529}:
                last = LLMError(f"{r.status_code}: {r.text[:200]}")
                time.sleep(delay)
                delay *= 2
                continue
            r.raise_for_status()
            return r.json()
        except httpx.HTTPError as exc:
            last = exc
            time.sleep(delay)
            delay *= 2
    raise LLMError(f"request failed after {retries} attempts: {last}")


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, model: str | None = None, api_key: str | None = None, base_url: str | None = None):
        self.model = model or os.getenv("ONBOARD_MODEL", "claude-sonnet-5-5")
        self.api_key = api_key or os.getenv("ANTHROPIC_API_KEY")
        self.base_url = base_url or os.getenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
        if not self.api_key:
            raise LLMError("ANTHROPIC_API_KEY is not set")

    def complete_json(self, system: str, user: str) -> tuple[dict, Usage]:
        t0 = time.perf_counter()
        data = _post_with_retry(
            f"{self.base_url}/v1/messages",
            {"x-api-key": self.api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            {"model": self.model, "max_tokens": 4096, "temperature": 0, "system": system,
             "messages": [{"role": "user", "content": user}]},
        )
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        u = data.get("usage", {})
        usage = Usage(self.name, self.model, u.get("input_tokens", 0), u.get("output_tokens", 0),
                      (time.perf_counter() - t0) * 1000)
        return extract_json(text), usage


class OpenAIProvider:
    name = "openai"

    def __init__(self, model: str | None = None, api_key: str | None = None, base_url: str | None = None):
        self.model = model or os.getenv("ONBOARD_MODEL", "gpt-4.1-mini")
        self.api_key = api_key or os.getenv("OPENAI_API_KEY")
        self.base_url = base_url or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
        if not self.api_key:
            raise LLMError("OPENAI_API_KEY is not set")

    def complete_json(self, system: str, user: str) -> tuple[dict, Usage]:
        t0 = time.perf_counter()
        data = _post_with_retry(
            f"{self.base_url}/chat/completions",
            {"authorization": f"Bearer {self.api_key}", "content-type": "application/json"},
            {"model": self.model, "temperature": 0, "response_format": {"type": "json_object"},
             "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
        )
        text = data["choices"][0]["message"]["content"]
        u = data.get("usage", {})
        usage = Usage(self.name, self.model, u.get("prompt_tokens", 0), u.get("completion_tokens", 0),
                      (time.perf_counter() - t0) * 1000)
        return extract_json(text), usage


class ScriptedProvider:
    """Replays canned responses. Used in tests and for offline demos of the LLM path."""

    name = "scripted"

    def __init__(self, responses: list[dict]):
        self.responses = list(responses)
        self.prompts: list[tuple[str, str]] = []

    def complete_json(self, system: str, user: str) -> tuple[dict, Usage]:
        self.prompts.append((system, user))
        if not self.responses:
            raise LLMError("scripted provider ran out of responses")
        return self.responses.pop(0), Usage(self.name, "scripted", len(user) // 4, 200, 1.0)


def get_provider(name: str | None) -> Provider | None:
    """Return a provider, or None for offline (heuristic-only) mode."""
    name = (name or os.getenv("ONBOARD_PROVIDER", "offline")).lower()
    if name in {"offline", "none", ""}:
        return None
    if name == "anthropic":
        return AnthropicProvider()
    if name == "openai":
        return OpenAIProvider()
    raise ValueError(f"unknown provider {name!r}; use offline|anthropic|openai")

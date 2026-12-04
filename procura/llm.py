"""Thin LLM layer: one structured call in, one validated Pydantic object out.

Specialists depend on the `LLM` protocol, not on Anthropic directly, so tests
run offline with a fake and the model can be swapped via env vars:

    PROCURA_MODEL   (default claude-opus-5-5)
    PROCURA_EFFORT  (default high)   low | medium | high | xhigh | max
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

# USD per 1M tokens (input, output); first-party API list prices.
PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}


class LLMRefusal(RuntimeError):
    """The model declined; the specialist must hand off to a human."""


@dataclass
class Usage:
    model: str = ""
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0
    log: list[dict] = field(default_factory=list)

    @property
    def cost_usd(self) -> float:
        pin, pout = PRICES.get(self.model, (0.0, 0.0))
        return round((self.input_tokens * pin + self.output_tokens * pout) / 1e6, 4)

    def mark(self) -> tuple[int, int, int, int]:
        """Counters now, so one specialist run can report only its own share of a shared client."""
        return self.calls, self.input_tokens, self.output_tokens, len(self.log)

    def since(self, mark: tuple[int, int, int, int]) -> "Usage":
        c, i, o, n = mark
        return Usage(model=self.model, calls=self.calls - c, input_tokens=self.input_tokens - i,
                     output_tokens=self.output_tokens - o, log=self.log[n:])


class LLM(Protocol):
    usage: Usage

    def parse(self, *, system: str, user: str, schema: type[T], task: str) -> T: ...


class AnthropicLLM:
    def __init__(self, model: str | None = None, effort: str | None = None, max_tokens: int = 32000):
        import anthropic

        self.client = anthropic.Anthropic()
        self.model = model or os.getenv("PROCURA_MODEL", "claude-opus-5-5")
        self.effort = effort or os.getenv("PROCURA_EFFORT", "high")
        self.max_tokens = max_tokens
        self.usage = Usage(model=self.model)

    def parse(self, *, system: str, user: str, schema: type[T], task: str) -> T:
        t0 = time.perf_counter()
        # Streaming avoids HTTP timeouts on long documents; the helper returns
        # the final message with the schema-validated `parsed_output`.
        with self.client.messages.stream(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_format=schema,
            output_config={"effort": self.effort},
        ) as stream:
            resp = stream.get_final_message()
        dt = time.perf_counter() - t0

        self.usage.calls += 1
        self.usage.input_tokens += resp.usage.input_tokens
        self.usage.output_tokens += resp.usage.output_tokens
        self.usage.latency_s += dt
        self.usage.log.append(
            {"task": task, "model": self.model, "stop_reason": resp.stop_reason,
             "input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens,
             "latency_s": round(dt, 2)}
        )
        if resp.stop_reason == "refusal":
            cat = getattr(getattr(resp, "stop_details", None), "category", None)
            raise LLMRefusal(f"model declined task '{task}' (category={cat})")
        if resp.stop_reason == "max_tokens":
            raise RuntimeError(f"output truncated on task '{task}'; raise max_tokens or split the input")
        parsed = resp.parsed_output
        if parsed is None:
            raise RuntimeError(f"no structured output returned for task '{task}'")
        return parsed


def default_llm() -> LLM:
    return AnthropicLLM()

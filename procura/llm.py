"""Thin LLM layer: one structured call in, one validated Pydantic object out.

Specialists depend on the `LLM` protocol, not on a vendor, so tests run with a fake and the model is chosen by
env vars:

    PROCURA_BACKEND     anthropic (default) | local
    PROCURA_MODEL       cloud model (default claude-opus-5-5)
    PROCURA_EFFORT      cloud effort (default high)   low | medium | high | xhigh | max
    PROCURA_LOCAL_MODEL open-weight model served by Ollama (default qwen3:8b)
    OLLAMA_HOST         where Ollama listens (default http://127.0.0.1:11434)
    PROCURA_NUM_CTX     local context window in tokens (default 32768)

PROCURA_OFFLINE=1 always means the local backend: no prompt or document leaves the machine.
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


class BudgetExceeded(RuntimeError):
    """The next call could take the run past PROCURA_MAX_COST_USD, so it was not made."""


MIN_OUTPUT_TOKENS = 4000  # below this a structured answer is unlikely to fit; stop instead of paying for a cut-off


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
    def __init__(self, model: str | None = None, effort: str | None = None, max_tokens: int | None = None):
        import anthropic

        self.client = anthropic.Anthropic()
        self.model = model or os.getenv("PROCURA_MODEL", "claude-opus-5-5")
        self.effort = effort or os.getenv("PROCURA_EFFORT", "high")
        # the 5.5 models write up to 128K tokens; 64K leaves room for a long spec's requirement list
        self.max_tokens = max_tokens or int(os.getenv("PROCURA_MAX_OUTPUT", "64000"))
        cap = os.getenv("PROCURA_MAX_COST_USD", "").strip()
        self.max_cost = float(cap) if cap else None
        self.usage = Usage(model=self.model)

    def _output_budget(self, system: str, user: str, task: str) -> int:
        """Output tokens this call may use so that, even if it uses all of them, the run stays under the cap."""
        if self.max_cost is None:
            return self.max_tokens
        pin, pout = PRICES.get(self.model, (0.0, 0.0))
        if not pout:
            raise BudgetExceeded(f"no price known for {self.model}; cannot enforce PROCURA_MAX_COST_USD")
        est_in = (len(system) + len(user)) / 3.0  # conservative: real text is about 3.5 to 4 characters per token
        left = self.max_cost - self.usage.cost_usd - est_in * pin / 1e6
        tokens = min(self.max_tokens, int(left * 1e6 / pout))
        if tokens < MIN_OUTPUT_TOKENS:
            raise BudgetExceeded(f"stopped before '{task}': ${self.usage.cost_usd:.2f} spent of the "
                                 f"${self.max_cost:.2f} cap, and this call could pass it")
        return tokens

    def parse(self, *, system: str, user: str, schema: type[T], task: str) -> T:
        max_tokens = self._output_budget(system, user, task)
        t0 = time.perf_counter()
        # Streaming avoids HTTP timeouts on long documents; the helper returns
        # the final message with the schema-validated `parsed_output`.
        with self.client.messages.stream(
            model=self.model,
            max_tokens=max_tokens,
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


class LocalLLM:
    """An open-weight model served on this machine (or your private network) by Ollama. Structured output comes from
    Ollama's JSON-schema constrained decoding; the reply is validated with the same Pydantic schema as the cloud
    model's, and the same code checks run on it afterwards."""

    CHARS_PER_TOKEN = 3.2  # conservative; used only to refuse prompts that would not fit

    def __init__(self, model: str | None = None, host: str | None = None, num_ctx: int | None = None):
        self.model = model or os.getenv("PROCURA_LOCAL_MODEL", "qwen3:8b")
        host = host or os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")
        self.host = (host if "://" in host else f"http://{host}").rstrip("/")
        self.num_ctx = num_ctx or int(os.getenv("PROCURA_NUM_CTX", "32768"))
        self.think = os.getenv("PROCURA_LOCAL_THINK", "").lower() in ("1", "true", "yes")
        self.usage = Usage(model=f"local:{self.model}")

    def _post(self, body: dict) -> dict:
        import json
        import urllib.error
        import urllib.request

        req = urllib.request.Request(f"{self.host}/api/chat", data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        timeout_s = int(os.getenv("PROCURA_LOCAL_TIMEOUT", "1800"))
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as r:
                return json.loads(r.read().decode("utf-8"))
        except TimeoutError as e:  # the server is there but the answer is slow: say so, not "no server"
            raise RuntimeError(f"local model '{self.model}' gave no answer within {timeout_s} s; the machine may be "
                               "too slow for this context window: lower PROCURA_NUM_CTX (run_private.ps1 -Ctx) or "
                               "raise PROCURA_LOCAL_TIMEOUT") from e
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            if e.code == 404:
                raise RuntimeError(f"local model '{self.model}' is not pulled; run: ollama pull {self.model}") from e
            raise RuntimeError(f"local model server error {e.code}: {detail}") from e
        except (urllib.error.URLError, OSError) as e:
            raise RuntimeError(f"no local model server at {self.host} ({getattr(e, 'reason', e)}); start Ollama "
                               "(run_private.ps1 does)") from e

    def parse(self, *, system: str, user: str, schema: type[T], task: str) -> T:
        from pydantic import ValidationError

        est = int((len(system) + len(user)) / self.CHARS_PER_TOKEN)
        if est > self.num_ctx * 0.8:
            raise RuntimeError(f"task '{task}' needs about {est} tokens, over the local context window "
                               f"({self.num_ctx}); raise PROCURA_NUM_CTX or split the document")
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        last_err = ""
        for attempt in range(2):
            body = {"model": self.model, "messages": messages, "format": schema.model_json_schema(),
                    "stream": False, "options": {"temperature": 0, "num_ctx": self.num_ctx}}
            if self.think:
                body["think"] = True
            t0 = time.perf_counter()
            resp = self._post(body)
            dt = time.perf_counter() - t0
            pin, pout = int(resp.get("prompt_eval_count") or 0), int(resp.get("eval_count") or 0)
            self.usage.calls += 1
            self.usage.input_tokens += pin
            self.usage.output_tokens += pout
            self.usage.latency_s += dt
            self.usage.log.append({"task": task, "model": self.usage.model, "stop_reason": resp.get("done_reason"),
                                   "input_tokens": pin, "output_tokens": pout, "latency_s": round(dt, 2)})
            if pin >= self.num_ctx - 8:
                raise RuntimeError(f"task '{task}' filled the local context window ({self.num_ctx} tokens), so the "
                                   "input may have been cut; raise PROCURA_NUM_CTX or split the document")
            if resp.get("done_reason") == "length":
                raise RuntimeError(f"output truncated on task '{task}'; raise PROCURA_NUM_CTX")
            content = (resp.get("message") or {}).get("content", "")
            try:
                return schema.model_validate_json(content)
            except ValidationError as e:
                last_err = str(e)[:500]
                messages = messages + [{"role": "assistant", "content": content},
                                       {"role": "user", "content": f"That JSON did not match the schema: {last_err}. "
                                                                   "Reply again with corrected JSON only."}]
        raise RuntimeError(f"local model gave no valid structured output for task '{task}': {last_err}")


def backend() -> str:
    from .offline import is_offline

    return "local" if is_offline() else os.getenv("PROCURA_BACKEND", "anthropic").strip().lower()


def default_llm() -> LLM:
    return LocalLLM() if backend() == "local" else AnthropicLLM()

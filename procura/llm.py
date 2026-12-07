"""Thin LLM layer: one structured call in, one validated Pydantic object out.

Specialists depend on the `LLM` protocol, not on a vendor, so tests run with a fake and the model is chosen by
env vars:

    PROCURA_BACKEND     anthropic (default) | local | openai
    PROCURA_MODEL       cloud model (default claude-opus-5-5)
    PROCURA_EFFORT      cloud effort (default high)   low | medium | high | xhigh | max
    PROCURA_LOCAL_MODEL open-weight model served by Ollama (default qwen3:8b)
    OLLAMA_HOST         where Ollama listens (default http://127.0.0.1:11434)
    PROCURA_NUM_CTX     local context window in tokens (default 32768)

    openai: any server that speaks the OpenAI chat-completions API (OpenAI, Azure OpenAI, vLLM, LM Studio,
    llama.cpp server, Together, Groq, ...):
    PROCURA_OPENAI_BASE_URL  e.g. https://api.openai.com/v1 (default) or http://10.0.0.5:8000/v1
    PROCURA_OPENAI_MODEL     the model name that server expects (required)
    PROCURA_OPENAI_API_KEY   or OPENAI_API_KEY; may be empty for a server on your own network
    PROCURA_PRICE_IN / PROCURA_PRICE_OUT  USD per 1M tokens, so cost is reported and PROCURA_MAX_COST_USD works

PROCURA_OFFLINE=1 means the local backend, or the openai backend pointed at a server on this machine or your private
network (the offline guard blocks every other connection): no prompt or document leaves.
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
        return output_budget(self.usage, self.max_tokens, self.max_cost, system, user, task)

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


def output_budget(usage: "Usage", max_tokens: int, max_cost: float | None, system: str, user: str, task: str) -> int:
    """Output tokens a call may use so that, even if it uses all of them, the run stays under the cost cap."""
    if max_cost is None:
        return max_tokens
    pin, pout = PRICES.get(usage.model, (0.0, 0.0))
    if not pout:
        raise BudgetExceeded(f"no price known for {usage.model}; cannot enforce PROCURA_MAX_COST_USD")
    est_in = (len(system) + len(user)) / 3.0  # conservative: real text is about 3.5 to 4 characters per token
    left = max_cost - usage.cost_usd - est_in * pin / 1e6
    tokens = min(max_tokens, int(left * 1e6 / pout))
    if tokens < MIN_OUTPUT_TOKENS:
        raise BudgetExceeded(f"stopped before '{task}': ${usage.cost_usd:.2f} spent of the "
                             f"${max_cost:.2f} cap, and this call could pass it")
    return tokens


class OpenAICompatLLM:
    """Any server that speaks the OpenAI chat-completions API. Structured output is asked for with response_format
    json_schema (constrained decoding on vLLM, LM Studio and llama.cpp; best effort elsewhere), falls back to
    json_object with the schema in the prompt for servers that do not take a schema, and the reply is always
    validated with the same Pydantic schema, with one repair turn. Every code check after the model runs unchanged:
    a weaker model gets more of its quotes rejected and more findings handed to a person, never fewer."""

    def __init__(self, model: str | None = None, base_url: str | None = None, api_key: str | None = None,
                 max_tokens: int | None = None):
        self.model = model or os.getenv("PROCURA_OPENAI_MODEL", "").strip()
        if not self.model:
            raise RuntimeError("PROCURA_OPENAI_MODEL is not set: name the model the server expects")
        self.base_url = (base_url or os.getenv("PROCURA_OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        self.api_key = api_key if api_key is not None else (os.getenv("PROCURA_OPENAI_API_KEY")
                                                             or os.getenv("OPENAI_API_KEY") or "")
        self.max_tokens = max_tokens or int(os.getenv("PROCURA_MAX_OUTPUT", "16000"))
        cap = os.getenv("PROCURA_MAX_COST_USD", "").strip()
        self.max_cost = float(cap) if cap else None
        pin, pout = os.getenv("PROCURA_PRICE_IN", "").strip(), os.getenv("PROCURA_PRICE_OUT", "").strip()
        if pin and pout:
            PRICES[self.model] = (float(pin), float(pout))
        self.usage = Usage(model=self.model)
        self.schema_mode = "json_schema"   # downgraded to json_object once if the server refuses schemas
        self.token_field = "max_completion_tokens"  # older servers only know max_tokens

    def _post(self, body: dict) -> dict:
        import json
        import urllib.error
        import urllib.request

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(f"{self.base_url}/chat/completions", data=json.dumps(body).encode("utf-8"),
                                     headers=headers)
        timeout_s = int(os.getenv("PROCURA_OPENAI_TIMEOUT", "900"))
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:500]
            if e.code in (401, 403):
                raise RuntimeError(f"the server at {self.base_url} refused the API key ({e.code})") from e
            return {"_http_error": e.code, "_detail": detail}
        except TimeoutError as e:
            raise RuntimeError(f"model '{self.model}' gave no answer within {timeout_s} s; raise "
                               "PROCURA_OPENAI_TIMEOUT") from e
        except (urllib.error.URLError, OSError) as e:
            raise RuntimeError(f"no OpenAI-compatible server at {self.base_url} ({getattr(e, 'reason', e)})") from e

    def _body(self, messages: list[dict], schema: type[T], max_tokens: int) -> dict:
        body = {"model": self.model, "messages": messages, "temperature": 0, self.token_field: max_tokens}
        if self.schema_mode == "json_schema":
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": schema.__name__, "schema": schema.model_json_schema(), "strict": False}}
        else:
            body["response_format"] = {"type": "json_object"}
        return body

    def _call(self, messages: list[dict], schema: type[T], max_tokens: int) -> dict:
        for _ in range(3):  # at most: drop the schema, then rename the token field
            resp = self._post(self._body(messages, schema, max_tokens))
            if "_http_error" not in resp:
                return resp
            detail = resp["_detail"].lower()
            if resp["_http_error"] == 400 and self.token_field == "max_completion_tokens" and self.token_field in detail:
                self.token_field = "max_tokens"
            elif resp["_http_error"] == 400 and self.schema_mode == "json_schema" and (
                    "response_format" in detail or "json_schema" in detail or "schema" in detail):
                self.schema_mode = "json_object"  # the schema now travels in the prompt instead
                messages[0] = {**messages[0], "content": messages[0]["content"] + self._schema_note(schema)}
            else:
                raise RuntimeError(f"model server error {resp['_http_error']}: {resp['_detail'][:300]}")
        raise RuntimeError(f"model server error {resp['_http_error']}: {resp['_detail'][:300]}")

    @staticmethod
    def _schema_note(schema: type[T]) -> str:
        import json

        return "\n\nReply with one JSON object only, matching this JSON schema:\n" + json.dumps(schema.model_json_schema())

    def parse(self, *, system: str, user: str, schema: type[T], task: str) -> T:
        from pydantic import ValidationError

        max_tokens = output_budget(self.usage, self.max_tokens, self.max_cost, system, user, task)
        sys_msg = system + (self._schema_note(schema) if self.schema_mode != "json_schema" else "")
        messages = [{"role": "system", "content": sys_msg}, {"role": "user", "content": user}]
        last_err = ""
        for _ in range(2):
            t0 = time.perf_counter()
            resp = self._call(messages, schema, max_tokens)
            dt = time.perf_counter() - t0
            u = resp.get("usage") or {}
            pin, pout = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
            choice = (resp.get("choices") or [{}])[0]
            msg, finish = choice.get("message") or {}, choice.get("finish_reason")
            self.usage.calls += 1
            self.usage.input_tokens += pin
            self.usage.output_tokens += pout
            self.usage.latency_s += dt
            self.usage.log.append({"task": task, "model": self.model, "stop_reason": finish,
                                   "input_tokens": pin, "output_tokens": pout, "latency_s": round(dt, 2)})
            if msg.get("refusal") or finish == "content_filter":
                raise LLMRefusal(f"model declined task '{task}' ({msg.get('refusal') or finish})")
            if finish == "length":
                raise RuntimeError(f"output truncated on task '{task}'; raise PROCURA_MAX_OUTPUT or split the input")
            content = msg.get("content") or ""
            content = content.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
            try:
                return schema.model_validate_json(content)
            except ValidationError as e:
                last_err = str(e)[:500]
                messages = messages + [{"role": "assistant", "content": content},
                                       {"role": "user", "content": f"That JSON did not match the schema: {last_err}. "
                                                                   "Reply again with corrected JSON only."}]
        raise RuntimeError(f"model gave no valid structured output for task '{task}': {last_err}")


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

    chosen = os.getenv("PROCURA_BACKEND", "anthropic").strip().lower()
    if is_offline():  # offline: never a cloud API; an OpenAI-compatible server on your own network is allowed
        return "openai" if chosen == "openai" else "local"
    return chosen


def default_llm() -> LLM:
    b = backend()
    if b == "local":
        return LocalLLM()
    if b == "openai":
        return OpenAICompatLLM()
    if b != "anthropic":
        raise RuntimeError(f"PROCURA_BACKEND '{b}' is not one of anthropic, local, openai")
    return AnthropicLLM()

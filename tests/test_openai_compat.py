"""OpenAI-compatible backend, against a fake chat-completions server on 127.0.0.1 (no network, no key)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from pydantic import BaseModel

from procura import llm as llm_mod
from procura.llm import LLMRefusal, OpenAICompatLLM, backend, default_llm


class Answer(BaseModel):
    value: str
    count: int


class Fake:
    """Each test sets `replies` (popped in order) and `rules` (what the server refuses)."""

    def __init__(self):
        self.requests: list[dict] = []
        self.headers: list[dict] = []
        self.replies: list = []
        self.refuse_schema = False
        self.refuse_completion_field = False
        self.status = 200


def _server(fake: Fake):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            fake.requests.append(body)
            fake.headers.append(dict(self.headers))
            if self.path != "/v1/chat/completions":
                return self._send(404, {"error": "not found"})
            if fake.status != 200:
                return self._send(fake.status, {"error": {"message": "invalid api key"}})
            if fake.refuse_completion_field and "max_completion_tokens" in body:
                return self._send(400, {"error": {"message": "Unrecognized request argument: max_completion_tokens"}})
            if fake.refuse_schema and body["response_format"]["type"] == "json_schema":
                return self._send(400, {"error": {"message": "response_format json_schema is not supported"}})
            r = fake.replies.pop(0)
            content, finish, refusal = (r, "stop", None) if isinstance(r, str) else r
            self._send(200, {"choices": [{"message": {"role": "assistant", "content": content, "refusal": refusal},
                                          "finish_reason": finish}],
                             "usage": {"prompt_tokens": 1000, "completion_tokens": 200}})

        def _send(self, code, obj):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def fake(monkeypatch):
    f = Fake()
    srv = _server(f)
    monkeypatch.setenv("PROCURA_OPENAI_BASE_URL", f"http://127.0.0.1:{srv.server_port}/v1")
    monkeypatch.setenv("PROCURA_OPENAI_MODEL", "my-model")
    monkeypatch.delenv("PROCURA_OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for k in ("PROCURA_PRICE_IN", "PROCURA_PRICE_OUT", "PROCURA_MAX_COST_USD"):
        monkeypatch.delenv(k, raising=False)
    yield f
    srv.shutdown()
    llm_mod.PRICES.pop("my-model", None)


def _ask(m: OpenAICompatLLM) -> Answer:
    return m.parse(system="sys", user="user text", schema=Answer, task="t1")


def test_structured_call_with_schema(fake, monkeypatch):
    monkeypatch.setenv("PROCURA_OPENAI_API_KEY", "test-not-real")
    monkeypatch.setenv("PROCURA_PRICE_IN", "1.0")
    monkeypatch.setenv("PROCURA_PRICE_OUT", "4.0")
    fake.replies = ['{"value": "65 kA", "count": 3}']
    m = OpenAICompatLLM()
    assert _ask(m) == Answer(value="65 kA", count=3)
    req = fake.requests[0]
    assert req["model"] == "my-model" and req["temperature"] == 0
    assert req["response_format"]["type"] == "json_schema"
    assert req["response_format"]["json_schema"]["schema"]["properties"]["count"]["type"] == "integer"
    assert fake.headers[0]["Authorization"] == "Bearer test-not-real"
    assert m.usage.calls == 1 and m.usage.input_tokens == 1000 and m.usage.output_tokens == 200
    assert m.usage.cost_usd == pytest.approx(0.0018)            # 1000 x $1/M + 200 x $4/M


def test_no_key_sends_no_auth_header(fake):
    fake.replies = ['{"value": "x", "count": 1}']
    _ask(OpenAICompatLLM())
    assert "Authorization" not in fake.headers[0]


def test_server_without_schema_support_gets_the_schema_in_the_prompt(fake):
    fake.refuse_schema = True
    fake.replies = ['```json\n{"value": "x", "count": 1}\n```', '{"value": "y", "count": 2}']
    m = OpenAICompatLLM()
    assert _ask(m).value == "x"                                  # code fences are tolerated
    retry = fake.requests[1]
    assert retry["response_format"] == {"type": "json_object"} and '"count"' in retry["messages"][0]["content"]
    assert _ask(m).value == "y"                                   # remembered: no second refusal
    assert len(fake.requests) == 3 and '"count"' in fake.requests[2]["messages"][0]["content"]


def test_older_server_token_field(fake):
    fake.refuse_completion_field = True
    fake.replies = ['{"value": "x", "count": 1}']
    _ask(OpenAICompatLLM())
    assert "max_tokens" in fake.requests[-1] and "max_completion_tokens" not in fake.requests[-1]


def test_invalid_json_gets_one_repair_turn(fake):
    fake.replies = ['{"value": "x"}', '{"value": "x", "count": 7}']
    m = OpenAICompatLLM()
    assert _ask(m).count == 7 and m.usage.calls == 2
    assert "did not match the schema" in fake.requests[1]["messages"][-1]["content"]
    fake.replies = ["not json", "still not json"]
    with pytest.raises(RuntimeError, match="no valid structured output"):
        _ask(m)


def test_refusal_truncation_and_bad_key(fake):
    fake.replies = [("", "stop", "I can't help with that")]
    with pytest.raises(LLMRefusal):
        _ask(OpenAICompatLLM())
    fake.replies = [('{"value": "x", "co', "length", None)]
    with pytest.raises(RuntimeError, match="truncated"):
        _ask(OpenAICompatLLM())
    fake.status = 401
    with pytest.raises(RuntimeError, match="refused the API key"):
        _ask(OpenAICompatLLM())


def test_cost_cap_needs_a_price(fake, monkeypatch):
    monkeypatch.setenv("PROCURA_MAX_COST_USD", "1.00")
    with pytest.raises(llm_mod.BudgetExceeded, match="no price"):
        _ask(OpenAICompatLLM())


def test_backend_selection(monkeypatch):
    monkeypatch.delenv("PROCURA_OFFLINE", raising=False)
    monkeypatch.setenv("PROCURA_BACKEND", "openai")
    monkeypatch.setenv("PROCURA_OPENAI_MODEL", "my-model")
    assert backend() == "openai" and isinstance(default_llm(), OpenAICompatLLM)
    monkeypatch.setenv("PROCURA_OFFLINE", "1")          # offline keeps an OpenAI-compatible server on your network
    assert backend() == "openai"
    monkeypatch.setenv("PROCURA_BACKEND", "anthropic")  # but never a cloud API
    assert backend() == "local"
    monkeypatch.delenv("PROCURA_OFFLINE")
    monkeypatch.setenv("PROCURA_BACKEND", "gpt")
    with pytest.raises(RuntimeError, match="not one of"):
        default_llm()
    monkeypatch.setenv("PROCURA_BACKEND", "openai")
    monkeypatch.delenv("PROCURA_OPENAI_MODEL")
    with pytest.raises(RuntimeError, match="PROCURA_OPENAI_MODEL"):
        default_llm()


def test_compliance_runs_end_to_end_on_it(fake, tmp_path):
    """The whole specialist on the new backend: the same grounding drops a made-up quote."""
    from procura import api
    from tests.test_compliance import EXTRACTION, _ev

    spec = tmp_path / "spec.md"
    spec.write_text("=== PAGE 1 ===\n2.2 RATINGS\nC. Short-circuit current rating: fully rated, not less than 65 kA "
                    "symmetrical at 480 V.\n", encoding="utf-8")
    sub = tmp_path / "seller.md"
    sub.write_text("=== PAGE 1 ===\nShort circuit rating: 50 kA symmetrical at 480 V\n", encoding="utf-8")
    ext = {"requirements": [dict(EXTRACTION["requirements"][0], page=1, doc_id="spec")]}
    fake.replies = [json.dumps(ext), json.dumps({"evaluations": [
        _ev("R-2.2.C-1", "deviates", "50 kA", "seller", 1, "Short circuit rating: 50 kA symmetrical at 480 V")]})]
    out = api.run_compliance(str(spec), [str(sub)], "seller", llm=OpenAICompatLLM())
    f = out["result"]["findings"]
    assert out["meta"]["model"] == "my-model" and out["meta"]["llm_calls"] == 2
    assert len(f) == 1 and f[0]["requirement"]["req_id"] == "R-2.2.C-1"
    assert f[0]["status"] == "deviates" and f[0]["evidence"][0]["verified"]   # 50 kA < 65 kA, checked by code
    assert "2.2.C" in out["result"]["critical_deviations"][0]

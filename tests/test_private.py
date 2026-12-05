"""Private deployment: the local open-weight backend and offline mode (no connection leaves the machine)."""

import json
import socket

import pytest

from procura import offline
from procura.llm import AnthropicLLM, LocalLLM, default_llm
from procura.specialists.product_discovery import _Identity
from procura.web import LocalLibrary, WebSearch, default_searcher


@pytest.fixture
def offline_on(monkeypatch):
    monkeypatch.setenv("PROCURA_OFFLINE", "1")
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("PROCURA_PRIVATE_HOSTS", raising=False)
    offline.enforce()
    yield
    offline.release()


def test_offline_blocks_outside_connections_and_lookups(offline_on):
    with pytest.raises(offline.OfflineViolation):
        socket.create_connection(("93.184.216.34", 443), timeout=1)
    with pytest.raises(offline.OfflineViolation):
        socket.getaddrinfo("api.anthropic.com", 443)


def test_offline_still_allows_this_machine(offline_on):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    try:
        c = socket.create_connection(srv.getsockname(), timeout=2)
        c.close()
    finally:
        srv.close()


def test_offline_allows_the_private_model_server(offline_on, monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "http://10.0.0.7:11434")
    assert offline._is_local_host("10.0.0.7")
    assert not offline._is_local_host("10.0.0.8")


def test_offline_means_local_model_and_local_library(monkeypatch):
    monkeypatch.setenv("PROCURA_OFFLINE", "1")
    monkeypatch.setenv("PROCURA_BACKEND", "anthropic")  # offline wins over a cloud setting
    assert isinstance(default_llm(), LocalLLM)
    assert isinstance(default_searcher(kind="products"), LocalLibrary)
    monkeypatch.delenv("PROCURA_OFFLINE")
    monkeypatch.setenv("PROCURA_BACKEND", "local")
    assert isinstance(default_llm(), LocalLLM)
    monkeypatch.setenv("PROCURA_BACKEND", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-key")
    assert isinstance(default_llm(), AnthropicLLM)
    assert isinstance(default_searcher(kind="products"), WebSearch)


def _reply(obj, done="stop", pin=100, pout=20):
    return {"message": {"content": obj if isinstance(obj, str) else json.dumps(obj)}, "done_reason": done,
            "prompt_eval_count": pin, "eval_count": pout}


def test_local_model_output_is_schema_checked_and_retried_once(monkeypatch):
    llm = LocalLLM(model="qwen3:8b")
    sent = []
    replies = [_reply('{"is_product_data": "maybe"}'),
               _reply({"is_product_data": True, "manufacturer": "Harlow Electric", "product": "HX", "quote": "Harlow"})]
    monkeypatch.setattr(llm, "_post", lambda body: sent.append(body) or replies.pop(0))
    out = llm.parse(system="s", user="u", schema=_Identity, task="identify_x")
    assert out.manufacturer == "Harlow Electric"
    assert sent[0]["format"]["properties"]["is_product_data"]["type"] == "boolean"
    assert sent[0]["options"]["temperature"] == 0 and sent[0]["stream"] is False
    assert "did not match the schema" in sent[1]["messages"][-1]["content"]
    assert llm.usage.calls == 2 and llm.usage.cost_usd == 0.0 and llm.usage.model == "local:qwen3:8b"


def test_local_model_refuses_input_that_would_be_cut(monkeypatch):
    llm = LocalLLM(model="qwen3:8b", num_ctx=4096)
    monkeypatch.setattr(llm, "_post", lambda body: pytest.fail("must not be sent"))
    with pytest.raises(RuntimeError, match="context window"):
        llm.parse(system="s", user="x" * 20000, schema=_Identity, task="t")
    monkeypatch.setattr(llm, "_post", lambda body: _reply({"is_product_data": False}, pin=4096))
    with pytest.raises(RuntimeError, match="filled the local context window"):
        llm.parse(system="s", user="short", schema=_Identity, task="t")


def test_local_model_server_missing_gives_a_clear_message():
    llm = LocalLLM(model="qwen3:8b", host="http://127.0.0.1:9")  # nothing listens on port 9
    with pytest.raises(RuntimeError, match="no local model server"):
        llm.parse(system="s", user="u", schema=_Identity, task="t")

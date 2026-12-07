"""Demo UI server: replay, live run (with a fake model), document access."""

import pytest
from starlette.testclient import TestClient

import procura.api as api_mod
from procura.ui.server import ROOT, build_app
from tests.conftest import FakeLLM
from tests.test_bid_leveling import READ_A, READ_B, READ_C
from tests.test_compliance import EXTRACTION, _ev

PROJECT = ROOT / "demo" / "project_alpha.json"


@pytest.fixture
def client():
    return TestClient(build_app(PROJECT))


def test_page_and_state(client):
    home = client.get("/")
    assert home.status_code == 200 and "How Procura compares" in home.text and 'href="/app' in home.text
    app_page = client.get("/app")
    assert app_page.status_code == 200 and "app.js" in app_page.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/landing.css").status_code == 200
    s = client.get("/api/state").json()
    assert s["mode"] == "empty" and len(s["project"]["vendors"]) == 3


def test_replay_loads_recorded_run(client):
    s = client.post("/api/replay").json()
    assert s["mode"] == "replay"
    assert set(s["compliance"]) == {"vendor_a_northbridge", "vendor_b_calder", "vendor_c_westmark"}
    assert s["leveling"]["result"]["recommended_vendor_id"] == "vendor_c_westmark"
    # risk is recomputed from the leveling award: MSB-1 uses Westmark's quote
    msb = next(i for i in s["risk"]["result"]["items"] if i["tag"] == "MSB-1")
    assert msb["forecast"]["vendor"] == "Westmark Switchgear Co."
    # per-run usage adds up to the whole recorded chain
    total = sum(e["meta"]["cost_usd"] for e in s["compliance"].values()) + s["leveling"]["meta"]["cost_usd"] \
        + s["requirements"]["meta"]["cost_usd"]
    assert total == pytest.approx(0.66, abs=0.01)


def test_documents_only_from_project(client):
    d = client.get("/api/doc", params={"id": "vendor_b_calder"}).json()
    assert d["kind"] == "text" and any("50 kA" in p for p in d["pages"])
    assert client.get("/api/doc", params={"id": "schedule"}).json()["kind"] == "table"
    assert client.get("/api/doc", params={"id": "../../secrets"}).status_code == 404


def test_live_needs_key(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    r = client.post("/api/run/compliance", json={"vendor_id": "vendor_a_northbridge"})
    assert r.status_code == 400 and "ANTHROPIC_API_KEY" in r.json()["error"]


def test_live_run_full_chain(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    llms = []

    def fake():
        llm = FakeLLM({
            "extract_requirements": EXTRACTION,
            "evaluate_vendor_a": {"evaluations": [
                _ev("R-2.2.C-1", "complies", "100 kA", "vendor_a_northbridge", 2, "100 kA symmetrical at 480 V, fully rated")]},
            "evaluate_vendor_b": {"evaluations": [
                _ev("R-2.2.C-1", "deviates", "50 kA", "vendor_b_calder", 2, "Short circuit rating: 50 kA symmetrical at 480 V")]},
            "evaluate_vendor_c": {"evaluations": [
                _ev("R-2.2.C-1", "complies", "65,000 A", "vendor_c_westmark", 2, "65,000 A RMS symmetrical at 480 V")]},
            "read_bid_vendor_a": READ_A, "read_bid_vendor_b": READ_B, "read_bid_vendor_c": READ_C,
        })
        llms.append(llm)
        return llm

    monkeypatch.setattr(api_mod, "default_llm", fake)
    client.post("/api/reset")
    for vid in ("vendor_a_northbridge", "vendor_b_calder", "vendor_c_westmark"):
        s = client.post("/api/run/compliance", json={"vendor_id": vid}).json()
    assert s["mode"] == "live" and len(s["compliance"]) == 3
    # requirements extracted once, then reused: vendors 2 and 3 make one call each
    assert [lm.usage.calls for lm in llms] == [2, 1, 1]
    calder = s["compliance"]["vendor_b_calder"]["result"]
    assert "R-2.2.C-1" in calder["critical_deviations"]

    s = client.post("/api/run/leveling").json()
    assert s["leveling"]["result"]["vendors"][0]["vendor_id"] in {"vendor_c_westmark", "vendor_a_northbridge"}
    calder_lvl = next(v for v in s["leveling"]["result"]["vendors"] if v["vendor_id"] == "vendor_b_calder")
    assert calder_lvl["award_eligibility"] == "ineligible"

    s = client.post("/api/run/risk").json()
    assert s["risk"]["result"]["items"][0]["tag"] == "XFMR-1"


def test_beta_demo_replays(client):
    s = client.get("/api/state").json()
    assert [d["id"] for d in s["demos"]] == ["alpha", "beta"] and s["demo_id"] == "alpha"
    s = client.post("/api/project/demo", json={"demo": "beta"}).json()
    assert s["demo_id"] == "beta" and s["can"]["replay"] and s["can"]["risk"] and s["can"]["prequal"]
    s = client.post("/api/replay").json()
    assert set(s["compliance"]) == {"vendor_d_harrowgate", "vendor_e_kestrel", "vendor_f_brightwater"}
    assert s["leveling"]["result"]["recommended_vendor_id"] == "vendor_f_brightwater"
    # Beta's own schedule and procurement log: the generators are the item most at risk
    tags = [i["tag"] for i in s["risk"]["result"]["items"]]
    assert "GEN-B1" in tags and "XFMR-B1" in tags
    # back to Alpha, which still has its delivery risk
    s = client.post("/api/project/demo", json={"demo": "alpha"}).json()
    assert s["demo_id"] == "alpha" and client.post("/api/replay").json()["risk"] is not None

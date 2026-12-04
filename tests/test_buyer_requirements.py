"""Buyer-added requirements: checks the buyer types in beyond the spec, checked for every seller, clearly labelled."""

import pytest
from starlette.testclient import TestClient

import procura.api as api_mod
from procura.ui.server import ROOT, build_app
from tests.conftest import FakeLLM
from tests.test_compliance import EXTRACTION, _ev

PROJECT = ROOT / "demo" / "project_alpha.json"
CALDER_WARRANTY = _ev("B-1", "deviates", "12 months", "vendor_b_calder", 1,
                      "Standard warranty: 12 months from shipment.", "12 months is less than 5 years.")
WARRANTY = {"attribute": "Warranty", "text": "Warranty of at least 5 years from substantial completion.",
            "operator": ">=", "value": "5 years", "critical": True}


@pytest.fixture
def client(tmp_path):
    return TestClient(build_app(PROJECT, uploads_root=tmp_path, access_code=""))


@pytest.fixture
def fake_model(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    made = []

    def make():
        llm = FakeLLM({"extract_requirements": EXTRACTION,
                       "evaluate_vendor_b": {"evaluations": [
                           _ev("R-2.2.C-1", "deviates", "50 kA", "vendor_b_calder", 2,
                               "Short circuit rating: 50 kA symmetrical at 480 V"),
                           CALDER_WARRANTY]}})
        made.append(llm)
        return llm
    monkeypatch.setattr(api_mod, "default_llm", make)
    return made


def test_add_check_only_the_new_requirement_then_remove(client, fake_model):
    s = client.post("/api/replay").json()
    before = s["compliance"]["vendor_b_calder"]["result"]
    s = client.post("/api/requirements/add", json=WARRANTY).json()
    req = s["buyer_requirements"][0]
    assert req["req_id"] == "B-1" and req["origin"] == "buyer" and req["critical"]
    assert req["source"]["doc_title"] == "Added by the buyer"
    assert set(s["pending_buyer"]) == {"vendor_a_northbridge", "vendor_b_calder", "vendor_c_westmark"}

    s = client.post("/api/run/buyer_checks", json={"vendor_id": "vendor_b_calder"}).json()
    after = s["compliance"]["vendor_b_calder"]
    # only the new requirement was sent to the model: one call, and the recorded findings are all still there
    assert [lm.usage.calls for lm in fake_model] == [1]
    assert len(after["result"]["findings"]) == len(before["findings"]) + 1
    b1 = next(f for f in after["result"]["findings"] if f["requirement"]["req_id"] == "B-1")
    assert b1["status"] == "deviates" and b1["evidence"][0]["verified"]
    assert "B-1" in after["result"]["critical_deviations"] and after["result"]["recommendation"] == "revise_and_resubmit"
    assert after["result"]["summary"]["deviates"] == before["summary"]["deviates"] + 1
    assert "vendor_b_calder" not in s["pending_buyer"] and s["leveling_stale"]

    s = client.post("/api/requirements/remove", json={"req_id": "B-1"}).json()
    res = s["compliance"]["vendor_b_calder"]["result"]
    assert s["buyer_requirements"] == [] and not s["pending_buyer"]
    assert len(res["findings"]) == len(before["findings"]) and "B-1" not in res["critical_deviations"]
    assert res["summary"] == before["summary"]


def test_full_run_includes_buyer_requirements(client, fake_model):
    client.post("/api/reset")
    client.post("/api/requirements/add", json=WARRANTY)
    s = client.post("/api/run/compliance", json={"vendor_id": "vendor_b_calder"}).json()
    ids = [f["requirement"]["req_id"] for f in s["compliance"]["vendor_b_calder"]["result"]["findings"]]
    assert "R-2.2.C-1" in ids and "B-1" in ids
    # the spec list reused by the next seller does not carry a stale copy of the buyer's list
    used = s["compliance"]["vendor_b_calder"]["result"]["requirements_used"]
    assert sum(r["req_id"] == "B-1" for r in used) == 1 and not s["pending_buyer"]


@pytest.mark.parametrize("body,msg", [
    ({"attribute": "Warranty", "text": "Warranty of 5 years.", "operator": ">=", "value": ""}, "value"),
    ({"attribute": "X", "text": "ok", "operator": "text"}, "few words"),
    ({"attribute": "X", "text": "Painted in owner's colour.", "operator": "maybe"}, "comparison"),
])
def test_bad_requirements_refused(client, body, msg):
    r = client.post("/api/requirements/add", json=body)
    assert r.status_code == 400 and msg in r.json()["error"]


def test_paid_check_needs_the_access_code(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    c = TestClient(build_app(PROJECT, uploads_root=tmp_path, access_code="code-123"))
    c.post("/api/replay")
    assert c.post("/api/requirements/add", json=WARRANTY).status_code == 200  # adding is free
    assert c.post("/api/run/buyer_checks", json={"vendor_id": "vendor_b_calder"}).status_code == 403

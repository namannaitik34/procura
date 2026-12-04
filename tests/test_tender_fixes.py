"""Fixes found on a real tender (spare parts, Ukraine): 'or equivalent' applied consistently, seller names checked
against the document, one PDF used as both submittal and price offer, a checklist built from the spec, optional
bidder-eligibility checks, and reopening an uploaded project."""

import json

import pytest
from starlette.testclient import TestClient

import procura.ui.server as server_mod
from procura import api
from procura.ingest import load_document
from procura.specialists import bid_leveling
from procura.ui.server import ROOT, build_app
from tests.conftest import FakeLLM

PROJECT = ROOT / "demo" / "project_alpha.json"
SPEC = """=== PAGE 1 ===
# Notice of simplified procurement: spare parts for vehicles
Where the technical specification refers to a brand, catalogue number or manufacturer, the words "or equivalent" apply.
The bidder must provide an extract from the register of legal entities.
=== PAGE 2 ===
# Annex 3 - Technical requirements
1 Front hub assembly 402024X01A pcs 4
2 Timing chain kit 13014EB300 pcs 2
Warranty operating period: at least 12 months from fitting.
"""
BID = """=== PAGE 1 ===
# Bidder 3 - AVTOSHYNY-PROZORO LLC
Total bid price: UAH 266,150.00, VAT 0.00.
402024X01A 413020 Japko (Italy) pcs 4 4,254.15 17,016.60
13014EB300 13014EB300 Nissan (Japan) pcs 2 16,257.90 32,515.80
Warranty: 6 months of operation.
"""
EXTRACTION = {"language": "en", "requirements": [
    {"section": "Annex 3 / 1", "page": 2, "quote": "1 Front hub assembly 402024X01A pcs 4", "attribute": "front hub catalogue number",
     "operator": "==", "value": "402024X01A", "critical": True, "allows_equivalent": True},
    {"section": "Annex 3 / W", "page": 2, "quote": "Warranty operating period: at least 12 months from fitting.",
     "attribute": "warranty", "operator": ">=", "value": "12 months", "critical": True},
    {"section": "Notice / E", "page": 1, "quote": "The bidder must provide an extract from the register of legal entities.",
     "attribute": "register extract", "operator": "present", "value": None, "critical": True, "group": "eligibility"},
]}


def _ev(rid, status, value, quote, substitute=False):
    return {"req_id": rid, "status": status, "submitted_value": value, "evidence_doc_id": "bid", "evidence_page": 1,
            "evidence_quote": quote, "explanation": ".", "substitute_offered": substitute}


@pytest.fixture
def docs(tmp_path):
    (tmp_path / "spec.md").write_text(SPEC, encoding="utf-8")
    (tmp_path / "bid.md").write_text(BID, encoding="utf-8")
    return tmp_path


def _run(docs, evals, include_eligibility=False):
    llm = FakeLLM({"extract_requirements": EXTRACTION, "evaluate_": {"evaluations": evals}})
    env = api.run_compliance(str(docs / "spec.md"), [str(docs / "bid.md")], "bid", llm=llm,
                             include_eligibility=include_eligibility)
    return {f["requirement"]["req_id"]: f for f in env["result"]["findings"]}, env


# ---------------------------------------------------------------------------------------------- 1. or equivalent
def test_equivalent_part_is_not_a_deviation_when_the_spec_allows_it(docs):
    hub = "402024X01A 413020 Japko (Italy) pcs 4 4,254.15 17,016.60"
    f, env = _run(docs, [_ev("R-Annex 3 / 1-1", "deviates", "413020 Japko", hub, substitute=True),
                         _ev("R-Annex 3 / W-1", "deviates", "6 months", "Warranty: 6 months of operation.")])
    hub_f = f["R-Annex 3 / 1-1"]
    assert hub_f["requirement"]["allows_equivalent"] is True
    assert hub_f["status"] == "needs_review" and "allows equivalents" in hub_f["explanation"] and hub_f["needs_human"]
    # a real failure still counts: 6 months of warranty against at least 12
    assert f["R-Annex 3 / W-1"]["status"] == "deviates"
    assert env["result"]["critical_deviations"] == ["R-Annex 3 / W-1-1"] or "R-Annex 3 / W-1" in env["result"]["critical_deviations"]


def test_without_an_equivalents_clause_a_substitute_still_deviates(docs):
    ext = json.loads(json.dumps(EXTRACTION))
    ext["requirements"][0]["allows_equivalent"] = False
    llm = FakeLLM({"extract_requirements": ext, "evaluate_": {"evaluations": [
        _ev("R-Annex 3 / 1-1", "deviates", "413020 Japko", "402024X01A 413020 Japko (Italy) pcs 4 4,254.15 17,016.60", True)]}})
    env = api.run_compliance(str(docs / "spec.md"), [str(docs / "bid.md")], "bid", llm=llm)
    assert env["result"]["findings"][0]["status"] == "deviates"


# ---------------------------------------------------------------------------------------------- 4. eligibility
class _CaptureLLM(FakeLLM):
    def parse(self, *, system, user, schema, task):
        self.systems = getattr(self, "systems", []) + [system]
        return super().parse(system=system, user=user, schema=schema, task=task)


def test_eligibility_requirements_only_when_asked(docs):
    f, _ = _run(docs, [], include_eligibility=True)
    assert f["R-Notice / E-1"]["requirement"]["group"] == "eligibility"
    f, _ = _run(docs, [], include_eligibility=False)
    assert f["R-Notice / E-1"]["requirement"]["group"] == "technical"   # out of scope unless the buyer asks
    llm = _CaptureLLM({"extract_requirements": EXTRACTION, "evaluate_": {"evaluations": []}})
    api.run_compliance(str(docs / "spec.md"), [str(docs / "bid.md")], "bid", llm=llm, include_eligibility=True)
    assert "BIDDER ELIGIBILITY" in llm.systems[0]


# ---------------------------------------------------------------------------------------------- 3. checklist from spec
def test_checklist_from_spec_quotes_the_spec_and_drops_inventions(docs):
    llm = FakeLLM({"build_checklist": {"items": [
        {"description": "Front hub assembly 402024X01A x4", "page": 2, "quote": "1 Front hub assembly 402024X01A pcs 4"},
        {"description": "Timing chain kit 13014EB300 x2", "page": 2, "quote": "2 Timing chain kit 13014EB300 pcs 2"},
        {"description": "Free coffee", "page": 2, "quote": "3 Free coffee machine pcs 1"},
    ]}})
    items, sources, dropped = bid_leveling.checklist_from_spec(load_document(docs / "spec.md"), llm)
    assert [i.scope_id for i in items] == ["S1", "S2"] and all(s.verified for s in sources)
    assert len(dropped) == 1 and "Free coffee" in dropped[0]


# ---------------------------------------------------------------------------------------------- 2 + 3 in the app
@pytest.fixture
def client(tmp_path):
    return TestClient(build_app(PROJECT, uploads_root=tmp_path, access_code=""))


def _project(client, docs):
    return client.post("/api/upload/project", data={"name": "Tender"},
                       files={"spec": ("spec.md", (docs / "spec.md").read_bytes())}).json()


def _seller(client, name, text, **extra):
    return client.post("/api/upload/vendor", data={"name": name, **extra}, files={"submittal": ("s.md", text.encode())})


def test_seller_names_are_checked_against_the_document(client, docs):
    _project(client, docs)
    r = _seller(client, "Bidder 3 - AVTOSHYNY-PROZORO LLC", BID)
    assert r.status_code == 200 and r.json()["warning"] is None
    # same name twice is refused
    r = _seller(client, "Bidder 3 - AVTOSHYNY-PROZORO LLC", BID)
    assert r.status_code == 400 and "already" in r.json()["error"]
    # the wrong file under a typed name is flagged, with what the document actually says
    other = BID.replace("Bidder 3 - AVTOSHYNY-PROZORO LLC", "Bidder 4 - YEZAPCHASTYNY LLC")
    r = _seller(client, "Bidder 3 - AVTOSHYNY PROZORO second copy", other).json()
    assert "Bidder 4 - YEZAPCHASTYNY LLC" in r["warning"]
    vid = r["project"]["vendors"][-1]["vendor_id"]
    # renaming to what the document says clears the warning
    s = client.post("/api/upload/rename_vendor", json={"vendor_id": vid, "name": "Bidder 4 - YEZAPCHASTYNY LLC"}).json()
    v = next(x for x in s["project"]["vendors"] if x["vendor_id"] == vid)
    assert v["name"] == "Bidder 4 - YEZAPCHASTYNY LLC" and "name_warning" not in v and s["warning"] is None


def test_blank_name_takes_the_document_title(client, docs):
    _project(client, docs)
    s = _seller(client, "", BID).json()
    assert s["project"]["vendors"][0]["name"] == "Bidder 3 - AVTOSHYNY-PROZORO LLC"


def test_one_pdf_as_submittal_and_price_offer_and_checklist_built_for_leveling(client, docs, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    _project(client, docs)
    s = _seller(client, "", BID, use_as_bid="on").json()
    v = s["project"]["vendors"][0]
    assert v["bid"] == v["submittal"] and s["can"]["leveling"] and not s["project"].get("checklist")
    seen = {}

    def fake_build(spec_path, out_path, package=""):
        from pathlib import Path
        Path(out_path).write_text(json.dumps({"items": [{"scope_id": "S1", "description": "Front hub"}]}), "utf-8")
        seen["built"] = out_path
        return {"result": {"items": 1, "dropped": []}}

    def fake_level(bids, checklist_path, compliance, package):
        seen["checklist"], seen["bids"] = checklist_path, bids
        return {"result": {"vendors": [], "currency": "UAH"}, "meta": {}}

    monkeypatch.setattr(server_mod.api, "run_build_checklist", fake_build)
    monkeypatch.setattr(server_mod.api, "run_level_bids", fake_level)
    s = client.post("/api/run/leveling").json()
    assert seen["checklist"] == seen["built"] and seen["bids"][0]["bid_path"].endswith("_sub.md")
    assert s["project"]["checklist"].endswith("scope_checklist.json") and s["project"]["checklist_auto"] == 1


def test_leveling_without_any_price_offer_explains_what_to_do(client, docs, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    _project(client, docs)
    _seller(client, "", BID)
    r = client.post("/api/run/leveling")
    assert r.status_code == 400 and "also contains the price offer" in r.json()["error"]


# ---------------------------------------------------------------------------------------------- reopen
def test_reopen_an_uploaded_project_after_a_restart(tmp_path, docs):
    c = TestClient(build_app(PROJECT, uploads_root=tmp_path, access_code=""))
    pid = _project(c, docs)["project"]["project_id"]
    _seller(c, "", BID)
    fresh = TestClient(build_app(PROJECT, uploads_root=tmp_path, access_code=""))   # a restart: new memory
    assert fresh.get("/api/state").json()["source"] == "demo"
    assert [p["project_id"] for p in fresh.get("/api/projects").json()["projects"]] == [pid]
    s = fresh.post("/api/project/open", json={"project_id": pid}).json()
    assert s["source"] == "upload" and s["project"]["vendors"][0]["doc_title"].startswith("Bidder 3")
    assert fresh.post("/api/project/open", json={"project_id": "../etc"}).status_code == 400


# ---------------------------------------------------------------------------------------------- Documents screen
def test_project_name_defaults_to_the_spec_file_name(client, docs):
    s = client.post("/api/upload/project", data={"name": ""},
                    files={"spec": ("Ukraine_spare-parts_tender.md", (docs / "spec.md").read_bytes())}).json()
    assert s["project"]["name"] == "Ukraine spare parts tender"


def test_price_offer_can_be_changed_after_upload(client, docs):
    _project(client, docs)
    vid = _seller(client, "", BID).json()["project"]["vendors"][0]["vendor_id"]
    v = lambda s: s["project"]["vendors"][0]
    s = client.post("/api/upload/vendor_bid", data={"vendor_id": vid, "mode": "same"}).json()
    assert v(s)["bid"] == v(s)["submittal"] and s["can"]["leveling"]
    s = client.post("/api/upload/vendor_bid", data={"vendor_id": vid, "mode": "file"},
                    files={"bid": ("q.md", BID.replace("Bidder 3", "Price offer of Bidder 3").encode())}).json()
    assert v(s)["bid"].endswith(f"{vid}_bid.md")
    from procura.ui.uploads import REPO
    bid_file = REPO / v(s)["bid"]
    assert bid_file.exists()
    s = client.post("/api/upload/vendor_bid", data={"vendor_id": vid, "mode": "none"}).json()
    assert "bid" not in v(s) and not bid_file.exists() and not s["can"]["leveling"]
    r = client.post("/api/upload/vendor_bid", data={"vendor_id": vid, "mode": "file"})
    assert r.status_code == 400


def test_eligibility_can_be_switched_after_creation(client, docs):
    assert client.post("/api/upload/options", json={"check_eligibility": True}).status_code == 400   # demo project
    _project(client, docs)
    s = client.post("/api/upload/options", json={"check_eligibility": True}).json()
    assert s["project"]["check_eligibility"] is True


def test_a_result_that_arrives_after_switching_project_is_dropped(client, docs, monkeypatch):
    """Stopping a run in the browser cannot recall a model call already sent; when its answer comes back after the
    user moved to another project, it must not be written into that project."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    _project(client, docs)
    vid = _seller(client, "", BID).json()["project"]["vendors"][0]["vendor_id"]

    def slow_check(*args, **kwargs):
        client.post("/api/project/demo")          # the user switches project while the check runs
        return {"result": {"findings": []}, "meta": {}}

    monkeypatch.setattr(server_mod.api, "run_compliance", slow_check)
    r = client.post("/api/run/compliance", json={"vendor_id": vid})
    assert r.status_code == 409 and "not kept" in r.json()["error"]
    s = client.get("/api/state").json()
    assert s["source"] == "demo" and s["compliance"] == {}

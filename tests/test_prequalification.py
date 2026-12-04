"""Vendor pre-qualification with a fake model that makes the mistakes real models make."""

import json
from datetime import date

from procura import api
from procura.specialists.prequalification import dates_in
from tests.conftest import DATA, FakeLLM

LEVELING = json.loads((DATA.parents[1] / "demo" / "snapshot" / "leveling.json").read_text(encoding="utf-8"))
AS_OF, THROUGH = "2026-11-26", "2027-12-31"


def _st(doc, page, quote, value=None, expiry=None):
    return {"doc_id": doc, "page": page, "quote": quote, "value": value, "expiry_date": expiry}


def _a(cid, status, statements, why="."):
    return {"crit_id": cid, "status": status, "statements": statements, "explanation": why}


def _run(vid, answers, leveling=LEVELING):
    llm = FakeLLM({"prequalify_": {"answers": answers}})
    out = api.run_prequalification([str(DATA / "prequal" / f"prequal_{vid}.md")], vid, vid, as_of=AS_OF,
                                   required_through=THROUGH, leveling=leveling, llm=llm)
    return out, {f["criterion"]["crit_id"]: f for f in out["result"]["findings"]}


def test_westmark_award_is_conditional_on_a_renewed_insurance_certificate():
    d = "prequal_vendor_c_westmark"
    out, f = _run("vendor_c_westmark", [
        _a("Q-LIC-1", "meets", [_st(d, 1, "Contractor licence no. WSG-883104, valid.")]),
        _a("Q-INS-1", "meets", [_st(d, 2, "Each occurrence $2,000,000", "$2,000,000")]),
        # the model says the cover is fine; the code reads the expiry date and says it lapses too soon
        _a("Q-INS-2", "meets", [_st(d, 2, "04/01/2026 to 03/31/2027", None, "2027-03-31")]),
        _a("Q-INS-3", "meets", [_st(d, 2, "Workers compensation and employers liability")]),
        _a("Q-BND-1", "meets", [_st(d, 2, "single project bonding capacity for Westmark Switchgear Co., Inc. of "
                                          "$1,500,000", "$1,500,000")]),
        _a("Q-SAF-1", "meets", [_st(d, 1, "EMR (2026): 0.91.", "0.91")]),
        _a("Q-SAF-2", "missing", []),
        _a("Q-EXP-1", "meets", [_st(d, 1, "Established 2004 (22 years in business).", "22 years")]),
        _a("Q-EXP-2", "meets", [_st(d, 1, "Similar 4000 A switchboard projects in the last five years: 4", "4")]),
        _a("Q-FIN-1", "meets", [_st(d, 1, "Reviewed financial statements for fiscal year 2025 are enclosed.")]),
        _a("Q-LEG-1", "meets", [_st(d, 2, "declares that it is not debarred, suspended or sanctioned")]),
    ])
    r = out["result"]
    assert f["Q-INS-2"]["status"] == "expires_early" and f["Q-INS-2"]["stated_value"] == "2027-03-31"
    assert f["Q-INS-2"]["required_value"] == THROUGH
    # bonding is checked against Westmark's own leveled bid ($1,074,000), not a fixed number
    assert r["bid_total_usd"] == 1074000.0
    assert f["Q-BND-1"]["status"] == "meets" and "1,074,000" in f["Q-BND-1"]["explanation"]
    assert f["Q-SAF-2"]["status"] == "missing" and not f["Q-SAF-2"]["criterion"]["critical"]
    assert f["Q-EXP-1"]["status"] == "meets"
    assert r["decision"] == "conditional"
    assert any("renewed certificate" in x and "2027-12-31" in x for x in r["document_requests"])
    # Westmark is the recommended award: the hand-off says the award cannot be made yet
    assert "cannot be made yet" in r["award_check"]
    assert out["needs_human"] and out["human_review_reasons"][0] == r["award_check"]
    assert all(s["verified"] for s in f["Q-INS-1"]["evidence"])


def test_calder_conflicting_emr_and_wrong_model_verdicts_are_caught():
    d = "prequal_vendor_b_calder"
    out, f = _run("vendor_b_calder", [
        _a("Q-LIC-1", "meets", [_st(d, 1, "business licence no. CPS-22-5813, active")]),
        # model error: says 'meets' for a $1,000,000 limit against a $2,000,000 requirement
        _a("Q-INS-1", "meets", [_st(d, 1, "General liability: $1,000,000 each occurrence", "$1,000,000")]),
        _a("Q-INS-2", "meets", [_st(d, 2, "06/01/2026 to 05/31/2028", None, "2028-05-31")]),
        _a("Q-INS-3", "meets", [_st(d, 1, "Workers compensation: statutory limits")]),
        _a("Q-BND-1", "fails", [_st(d, 1, "Bonding capacity: $750,000 single project", "$750,000")]),
        # two documents, two figures: the model picked the friendly one
        _a("Q-SAF-1", "meets", [_st(d, 1, "Experience modification rate (EMR): 0.86", "0.86"),
                                _st(d, 2, "the experience modification rate effective 2026 is 1.24", "1.24")]),
        _a("Q-SAF-2", "meets", [_st(d, 1, "Total recordable incident rate (TRIR), 2026: 2.8", "2.8")]),
        _a("Q-EXP-1", "meets", [_st(d, 1, "Years in business: 7 years.", "7 years")]),
        _a("Q-EXP-2", "fails", [_st(d, 1, "Similar projects completed in the last 5 years: 2 projects.", "2")]),
        # model error: 'available upon request' counted as provided, with an invented quote
        _a("Q-FIN-1", "meets", [_st(d, 1, "Audited financial statements are attached.")]),
        _a("Q-LEG-1", "meets", [_st(d, 2, "Calder Power Systems LLC is not debarred, suspended or sanctioned")]),
    ])
    r = out["result"]
    assert f["Q-INS-1"]["status"] == "fails" and "code's result is used" in f["Q-INS-1"]["explanation"]
    assert f["Q-BND-1"]["status"] == "fails" and r["bid_total_usd"] == 1100400.0
    assert f["Q-SAF-1"]["status"] == "needs_review"
    assert "0.86" in f["Q-SAF-1"]["explanation"] and "1.24" in f["Q-SAF-1"]["explanation"]
    assert "fails the criterion" in f["Q-SAF-1"]["explanation"]
    assert f["Q-FIN-1"]["status"] == "missing" and f["Q-FIN-1"]["evidence"][0]["verified"] is False
    assert r["decision"] == "not_prequalified"
    assert any("conflicting figures" in x and "1.24" in x for x in r["document_requests"])
    assert r["award_check"] is None  # Calder is not the recommended award


def test_expiry_date_not_written_in_the_quote_is_not_used():
    d = "prequal_vendor_c_westmark"
    out, f = _run("vendor_c_westmark", [
        # model misreads the end of the policy period as 2028
        _a("Q-INS-2", "meets", [_st(d, 2, "04/01/2026 to 03/31/2027", None, "2028-03-31")]),
    ])
    assert f["Q-INS-2"]["status"] == "missing"
    assert "not written in its quote" in f["Q-INS-2"]["explanation"]
    # criteria the model skipped are never passed silently
    assert f["Q-LEG-1"]["status"] == "needs_review" and f["Q-LEG-1"]["needs_human"]


def test_northbridge_prequalified_and_bonding_needs_a_bid_amount():
    d = "prequal_vendor_a_northbridge"
    answers = [
        _a("Q-LIC-1", "meets", [_st(d, 3, "registration no. NB-0047712, is active and in good standing")]),
        _a("Q-INS-1", "meets", [_st(d, 2, "Each occurrence $2,000,000", "$2,000,000")]),
        _a("Q-INS-2", "meets", [_st(d, 2, "02/01/2026 to 01/31/2028", None, "2028-01-31")]),
        _a("Q-INS-3", "meets", [_st(d, 2, "Workers compensation and employers liability")]),
        _a("Q-BND-1", "meets", [_st(d, 2, "bonding capacity for Northbridge Electric Manufacturing, Inc. of "
                                          "$5,000,000 single project", "$5,000,000")]),
        _a("Q-SAF-1", "meets", [_st(d, 1, "Our experience modification rate for 2026 is 0.78", "0.78"),
                                _st(d, 2, "for 2026 is 0.78", "0.78")]),
        _a("Q-SAF-2", "meets", [_st(d, 1, "| 2026 | 0.78 | 1.7 |", "1.7")]),
        _a("Q-EXP-1", "meets", [_st(d, 1, "Years in business: 31 years.", "31 years")]),
        _a("Q-EXP-2", "meets", [_st(d, 1, "Similar projects completed in the last 5 years: 6 projects", "6")]),
        _a("Q-FIN-1", "meets", [_st(d, 1, "Audited financial statements for fiscal year 2025")]),
        _a("Q-LEG-1", "meets", [_st(d, 3, "is not debarred, suspended or excluded from public contracting")]),
    ]
    out, f = _run("vendor_a_northbridge", answers)
    assert out["result"]["decision"] == "prequalified", out["result"]["decision_reasons"]
    assert f["Q-SAF-1"]["status"] == "meets"  # two documents that agree are fine
    assert out["result"]["document_requests"] == []

    # without a leveled bid, the bonding check cannot be done: a person decides, nothing is assumed
    out, f = _run("vendor_a_northbridge", answers, leveling=None)
    assert f["Q-BND-1"]["status"] == "needs_review" and "No leveled bid" in f["Q-BND-1"]["explanation"]
    assert out["result"]["decision"] == "needs_review" and out["result"]["award_check"] is None


def test_dates_in_reads_common_formats():
    t = "Policy period 04/01/2026 to 03/31/2027; 31 March 2027; March 31, 2027; 2027-03-31; 31.03.2027"
    assert set(dates_in(t)) == {date(2026, 4, 1), date(2027, 3, 31)}


def test_prequal_is_an_mcp_tool():
    import asyncio

    from procura.server import server

    tools = asyncio.run(server.list_tools())
    assert "prequalify_vendor" in {t.name for t in tools}


# ---------------------------------------------------------------------------
# In the app: demo replay, uploads of company papers, the run endpoint
# ---------------------------------------------------------------------------

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import procura.ui.server as server_mod  # noqa: E402
from procura.ui.server import ROOT, build_app  # noqa: E402

PROJECT = ROOT / "demo" / "project_alpha.json"
BETA = ROOT / "data" / "project_beta"


@pytest.fixture
def client(tmp_path):
    return TestClient(build_app(PROJECT, uploads_root=tmp_path, access_code=""))


def test_demo_has_company_papers_and_serves_them(client):
    s = client.get("/api/state").json()
    assert s["can"]["prequal"] and s["prequal"] == {}
    assert "prequal_vendor_c_westmark" in s["documents"] and "prequal_criteria" in s["documents"]
    d = client.get("/api/doc?id=prequal_vendor_c_westmark").json()
    assert "03/31/2027" in d["pages"][1]


def test_run_prequal_uses_the_leveling_result_and_drops_a_stale_answer(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    seen = {}

    def fake(paths, vid, name, criteria, as_of, through, leveling):
        seen.update(paths=paths, vid=vid, through=through, leveling=leveling)
        return {"specialist": "vendor_prequalification", "result": {"decision": "conditional"}, "sources": [],
                "confidence": 0.8, "needs_human": True, "human_review_reasons": [], "meta": {}}

    monkeypatch.setattr(server_mod.api, "run_prequalification", fake)
    client.post("/api/replay")
    r = client.post("/api/run/prequal", json={"vendor_id": "vendor_c_westmark"})
    assert r.status_code == 200, r.text
    assert r.json()["prequal"]["vendor_c_westmark"]["result"]["decision"] == "conditional"
    assert seen["paths"][0].endswith("prequal_vendor_c_westmark.md") and seen["through"] == "2027-12-31"
    assert seen["leveling"]["result"]["recommended_vendor_id"] == "vendor_c_westmark"
    assert client.post("/api/run/prequal", json={"vendor_id": "nobody"}).status_code == 400

    def switching(*a):
        client.post("/api/project/demo")
        return fake(*a)

    monkeypatch.setattr(server_mod.api, "run_prequalification", switching)
    r = client.post("/api/run/prequal", json={"vendor_id": "vendor_a_northbridge"})
    assert r.status_code == 409 and client.get("/api/state").json()["prequal"] == {}


def test_seller_company_papers_upload_change_and_remove(client, tmp_path):
    spec = BETA / "spec" / "263213_engine_generators.md"
    sub = BETA / "submittals" / "vendor_d_harrowgate.md"
    papers = DATA / "prequal" / "prequal_vendor_a_northbridge.md"
    r = client.post("/api/upload/project", data={"name": "Gen"}, files={"spec": (spec.name, spec.read_bytes())})
    assert r.status_code == 200, r.text
    r = client.post("/api/upload/vendor", data={"name": "Harrowgate"},
                    files={"submittal": (sub.name, sub.read_bytes()), "prequal": ("papers.md", papers.read_bytes())})
    assert r.status_code == 200, r.text
    s = r.json()
    v = s["project"]["vendors"][0]
    assert v["prequal"].endswith("harrowgate_company.md") and s["can"]["prequal"]
    assert "harrowgate_company" in s["documents"]

    vid = v["vendor_id"]
    s = client.post("/api/upload/vendor_prequal", data={"vendor_id": vid, "mode": "same"}).json()
    assert s["project"]["vendors"][0]["prequal"] == s["project"]["vendors"][0]["submittal"]
    assert not list(tmp_path.glob("uploads/*/harrowgate_company.md"))  # the separate file is gone
    s = client.post("/api/upload/vendor_prequal", data={"vendor_id": vid, "mode": "none"}).json()
    assert "prequal" not in s["project"]["vendors"][0] and not s["can"]["prequal"]
    r = client.post("/api/upload/vendor_prequal", data={"vendor_id": vid, "mode": "file"})
    assert r.status_code == 400 and "company papers" in r.json()["error"]
    s = client.post("/api/upload/vendor_prequal", data={"vendor_id": vid, "mode": "file"},
                    files={"prequal": ("p.md", papers.read_bytes())}).json()
    assert s["project"]["vendors"][0]["prequal"].endswith("harrowgate_company.md")
    client.post("/api/upload/remove_vendor", json={"vendor_id": vid})
    assert not list(tmp_path.glob("uploads/*/harrowgate_*"))

"""Engineer + seller uploads in the demo UI."""

from pathlib import Path

import pytest
from starlette.testclient import TestClient

import procura.ui.server as server_mod
from procura.ui.server import ROOT, build_app
from procura.ui.uploads import UploadError, checklist_items

PROJECT = ROOT / "demo" / "project_alpha.json"
BETA = ROOT / "data" / "project_beta"
ALPHA = ROOT / "data" / "project_alpha"


def _f(path: Path, name: str | None = None):
    return (name or path.name, path.read_bytes())


@pytest.fixture
def client(tmp_path):
    return TestClient(build_app(PROJECT, uploads_root=tmp_path))


def _create(client, **extra_files):
    files = {"spec": _f(BETA / "spec" / "263213_engine_generators.md"),
             "checklist": ("scope.txt", b"Generator set per spec | \nFreight to site | $12,000\n- Load bank test | 8000\n")}
    files.update(extra_files)
    return client.post("/api/upload/project", data={"name": "My Gen Project", "package": "Genset G-1"}, files=files)


def test_engineer_creates_project_then_sellers_add_documents(client, tmp_path):
    r = _create(client)
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["source"] == "upload" and s["mode"] == "empty" and s["project"]["vendors"] == []
    assert s["can"] == {"replay": False, "compliance": False, "leveling": False, "risk": False, "prequal": False,
                        "discovery": True}
    assert (tmp_path / "uploads" / s["project"]["project_id"] / "project.json").exists()

    s = client.post("/api/upload/vendor", data={"name": "Harrowgate Power"},
                    files={"submittal": _f(BETA / "submittals" / "vendor_d_harrowgate.md"),
                           "bid": _f(BETA / "bids" / "bid_vendor_d_harrowgate.md")}).json()
    s = client.post("/api/upload/vendor", data={"name": "Kestrel"},
                    files={"submittal": _f(BETA / "submittals" / "vendor_e_kestrel.md")}).json()
    ids = [v["vendor_id"] for v in s["project"]["vendors"]]
    assert ids == ["harrowgate_power", "kestrel"]
    assert s["can"]["compliance"] and s["can"]["leveling"] and not s["can"]["risk"]

    # uploaded documents are viewable, by the ids the specialists will cite
    d = client.get("/api/doc", params={"id": "harrowgate_power_sub"}).json()
    assert d["kind"] == "text" and d["pages"]
    assert "spec" in s["documents"] and "scope_checklist" in s["documents"]

    # the checklist was converted from plain text, allowances parsed
    chk = client.get("/api/doc", params={"id": "scope_checklist"}).json()["pages"][0]
    assert '"allowance_usd": 12000.0' in chk and '"scope_id": "S3"' in chk

    s = client.post("/api/upload/remove_vendor", json={"vendor_id": "kestrel"}).json()
    assert [v["vendor_id"] for v in s["project"]["vendors"]] == ["harrowgate_power"]
    assert client.get("/api/doc", params={"id": "kestrel_sub"}).status_code == 404


def test_live_compliance_uses_uploaded_files(client, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    seen = {}

    def fake_run(spec, subs, vendor, package, reqs, llm=None, include_eligibility=False):
        seen.update(spec=spec, subs=subs, vendor=vendor, package=package)
        return {"result": {"findings": []}, "meta": {}}

    monkeypatch.setattr(server_mod.api, "run_compliance", fake_run)
    _create(client)
    client.post("/api/upload/vendor", data={"name": "Kestrel"},
                files={"submittal": _f(BETA / "submittals" / "vendor_e_kestrel.md")})
    s = client.post("/api/run/compliance", json={"vendor_id": "kestrel"}).json()
    assert seen["spec"].endswith("spec.md") and seen["subs"][0].endswith("kestrel_sub.md")
    assert seen["vendor"] == "kestrel" and seen["package"] == "Genset G-1"
    assert s["mode"] == "live" and "kestrel" in s["compliance"]
    # leveling and risk refuse clearly when their inputs are missing
    assert "bid" in client.post("/api/run/leveling").json()["error"]
    assert client.post("/api/run/risk").status_code == 400
    assert client.post("/api/replay").status_code == 400


def test_optional_delivery_risk_files(client):
    s = _create(client, schedule=_f(ALPHA / "schedule.csv"), procurement_log=_f(ALPHA / "procurement_log.csv")).json()
    assert s["can"]["risk"] and "lead_time_history" in s["documents"]
    s = client.post("/api/run/risk").json()
    assert s["risk"]["result"]["items"]


@pytest.mark.parametrize("files,msg", [
    ({"spec": ("spec.docx", b"x" * 100)}, "not accepted"),
    ({"spec": ("spec.md", b"tiny")}, "almost no text"),
    ({"spec": ("spec.pdf", b"%PDF-1.4 not really a pdf")}, "could not read"),
])
def test_bad_spec_refused(client, files, msg):
    r = client.post("/api/upload/project", data={"name": "X"}, files=files)
    assert r.status_code == 400 and msg in r.json()["error"]


def test_schedule_needs_log_and_right_columns(client):
    r = _create(client, schedule=_f(ALPHA / "schedule.csv"))
    assert r.status_code == 400 and "both" in r.json()["error"]
    r = _create(client, schedule=("schedule.csv", b"a,b\n1,2\n"), procurement_log=_f(ALPHA / "procurement_log.csv"))
    assert r.status_code == 400 and "equipment_tag" in r.json()["error"]


def test_uploaded_file_names_are_never_used_as_paths(client, tmp_path):
    spec = (BETA / "spec" / "263213_engine_generators.md").read_bytes()
    s = client.post("/api/upload/project", data={"name": "Evil"},
                    files={"spec": ("../../../outside.md", spec)}).json()
    saved = tmp_path / "uploads" / s["project"]["project_id"] / "spec.md"
    assert saved.exists() and not (tmp_path.parent / "outside.md").exists()


def test_sellers_need_a_project_of_their_own(client):
    r = client.post("/api/upload/vendor", data={"name": "Acme"},
                    files={"submittal": _f(BETA / "submittals" / "vendor_e_kestrel.md")})
    assert r.status_code == 400 and "project" in r.json()["error"]


def test_back_to_demo(client):
    _create(client)
    s = client.post("/api/project/demo").json()
    assert s["source"] == "demo" and len(s["project"]["vendors"]) == 3 and s["can"]["replay"]


def test_checklist_formats():
    csv_items = checklist_items(b"scope_id,description,allowance_usd\nA1,Freight,\"$5,000\"\nA2,Startup,\n", "c.csv")
    assert csv_items[0] == {"scope_id": "A1", "description": "Freight", "allowance_usd": 5000.0,
                            "allowance_source": "Allowance uploaded by the engineer"}
    assert csv_items[1]["allowance_usd"] is None
    js = checklist_items(b'{"items":[{"scope_id":"S1","description":"Base","allowance_usd":null}]}', "c.json")
    assert js == [{"scope_id": "S1", "description": "Base", "allowance_usd": None}]
    with pytest.raises(UploadError):
        checklist_items(b"name,cost\nx,1\n", "c.csv")
    with pytest.raises(UploadError):
        checklist_items(b"S1,a\n", "c.csv")  # header only, nothing usable

"""Resubmittal tracking: revision A vs revision B, no model calls."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from procura import api, cli, reviews
from procura.ingest import load_document
from procura.revisions import compare_runs, diff_documents, substitution

ROOT = Path(__file__).resolve().parents[1]
REV_A = ROOT / "data/project_alpha/submittals/vendor_b_calder.md"
REV_B = ROOT / "data/project_alpha/submittals/revisions/vendor_b_calder_rev_b.md"
SNAP = ROOT / "demo/snapshot/compliance_vendor_b_calder.json"


def _old() -> dict:
    return json.loads(SNAP.read_text(encoding="utf-8"))


def _new(old: dict) -> dict:
    """Revision B as the compliance specialist would score it (the edits rev B makes)."""
    env = copy.deepcopy(old)
    f = {x["requirement"]["req_id"]: x for x in env["result"]["findings"]}
    f["R-2.2.C-1"].update(status="complies", submitted_value="65 kA symmetrical at 480 V")
    f["R-2.3.A-1"].update(status="complies", submitted_value="copper, silver-plated")
    f["R-2.3.A-2"].update(status="complies", submitted_value="copper, silver-plated")
    f["R-2.5.B-1"].update(status="missing", submitted_value=None, evidence=[])     # the switch line was deleted
    f["R-2.5.A-1"].update(submitted_value="4000 A insulated case circuit breaker, catalogue CPS-IC40")
    f["R-2.2.A-1"]["status"] = "deviates"                                          # planted regression
    env["result"]["recommendation"] = "approve_as_noted"
    return env


@pytest.mark.parametrize("old,new,flag", [
    ("Main breaker: Eaton Magnum DS", "Main breaker: Siemens WL", "manufacturer"),
    ("Manufacturer: Northbridge", "Manufacturer: Westmark", "Manufacturer changed"),
    ("Breaker NW40H2", "Breaker NW40N1", "catalogue"),
    ("Main breaker: power circuit breaker", "Main breaker: catalogue CPS-IC40", "catalogue"),
    ("SCCR 50 kA, UL 891", "SCCR 65 kA, UL 891", None),            # a rating, not a product
    ("Voltage 480Y/277 V", "Voltage 208Y/120 V", None),
    ("Meter: Class 0.5, ANSI C12.20", "Meter: Class 0.2, ANSI C12.20", None),
    ("Enclosure IP54", "Enclosure IP31", None),
    ("SPD 40kA", "SPD 80kA", None),
])
def test_substitution_rule(old, new, flag):
    why = substitution(old, new)
    assert (why is None) if flag is None else (flag in why)


def test_document_diff_of_the_shipped_revision():
    d = diff_documents([load_document(REV_A)], [load_document(REV_B)])
    assert d["counts"] == {"added": 2, "removed": 2, "changed": 4, "substitutions": 1}
    sub = d["substitutions"][0]
    assert "CPS-IC40" in sub["substitution"] and sub["new"]["page"] == 2 and sub["old"]["page"] == 2
    assert any("Arc energy reduction" in r["text"] for r in d["removed"])
    assert any("65 kA" in c["new"]["text"] and "50 kA" in c["old"]["text"] for c in d["changed"])


def test_findings_compare_and_evidence_gone():
    old = _old()
    out = compare_runs(old, _new(old), old_docs=[load_document(REV_A)], new_docs=[load_document(REV_B)])
    r = out["result"]
    by = {i["req_id"]: i for i in r["items"]}
    assert by["R-2.2.C-1"]["change"] == "resolved" and by["R-2.3.A-2"]["change"] == "resolved"
    assert by["R-2.2.A-1"]["change"] == "regressed"
    assert by["R-2.5.B-1"]["change"] == "regressed"            # needs_review -> missing is worse
    assert by["R-2.5.A-1"]["change"] == "value_changed"
    assert by["R-1.1.A-1"]["change"] == "unchanged"
    assert r["items"][0]["change"] == "regressed"              # the worst news first
    assert any("Arc energy" in e["quote"] for e in by["R-2.5.B-1"].get("evidence_removed", []))
    assert "evidence_removed" not in by["R-1.1.A-1"]
    assert r["counts"]["resolved"] == 3 and r["counts"]["regressed"] == 2
    assert out["needs_human"] and any("substitution" in x for x in out["human_review_reasons"])
    assert out["meta"]["llm_calls"] == 0


def test_sign_offs_carry_forward_only_when_nothing_changed():
    old = _old()
    keep = next(f["requirement"]["req_id"] for f in old["result"]["findings"]
                if f["status"] == "complies" and f["requirement"]["req_id"] != "R-2.2.A-1")
    ds = [reviews.make_decision(old, keep, "Asha Rao", "accept"),
          reviews.make_decision(old, "R-2.2.A-1", "Asha Rao", "accept"),
          reviews.make_decision(old, "R-2.5.B-1", "Ben Ode", "override", "complies", "Switch shown on drawing E-4")]
    r = compare_runs(old, _new(old), ds, [load_document(REV_A)], [load_document(REV_B)], "20261207T190812Z-a1b2c3")
    res = r["result"]
    assert [d["item"] for d in res["carried_decisions"]] == [keep]
    assert res["carried_decisions"][0]["carried_from"] == "20261207T190812Z-a1b2c3"
    again = {a["item"]: a for a in res["review_again"]}
    assert set(again) == {"R-2.2.A-1", "R-2.5.B-1"} and "evidence removed" in again["R-2.5.B-1"]["why"]


def test_requirements_matched_by_text_when_ids_change():
    old = _old()
    new = _new(old)
    for f in new["result"]["findings"]:
        f["requirement"]["req_id"] = "NEW-" + f["requirement"]["req_id"]
    r = compare_runs(old, new)["result"]
    assert r["counts"]["new"] == 0 and r["counts"]["dropped"] == 0 and r["counts"]["resolved"] == 3


def test_api_and_cli(tmp_path, monkeypatch, capsys):
    old = _old()
    (tmp_path / "a.json").write_text(json.dumps(old), encoding="utf-8")
    (tmp_path / "b.json").write_text(json.dumps(_new(old)), encoding="utf-8")
    out = api.run_compare_revisions(str(tmp_path / "a.json"), str(tmp_path / "b.json"), [str(REV_A)], [str(REV_B)])
    assert out["result"]["documents"]["counts"]["substitutions"] == 1
    docs_only = api.run_compare_revisions(old_submittals=[str(REV_A)], new_submittals=[str(REV_B)])
    assert docs_only["needs_human"] and "items" not in docs_only["result"]
    assert "error" in api.run_compare_revisions(str(tmp_path / "a.json"))
    assert "error" in api.run_compare_revisions(str(tmp_path / "a.json"), str(ROOT / "demo/snapshot/leveling.json"))
    assert cli.main(["revisions", "--old-doc", str(REV_A), "--new-doc", str(REV_B)]) == 0
    assert "CPS-IC40" in capsys.readouterr().out


# ------------------------------------------------------------------------------------------------ the app
def test_app_compare_check_and_adopt(monkeypatch):
    from starlette.testclient import TestClient

    import procura.ui.server as server_mod

    c = TestClient(server_mod.build_app(ROOT / "demo/project_alpha.json"))
    s = c.post("/api/replay").json()
    assert "vendor_b_calder_rev_b" in s["documents"]
    assert c.get("/api/doc", params={"id": "vendor_b_calder_rev_b"}).json()["pages"]
    # free: documents only, no key needed
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    s = c.post("/api/revision/compare", json={"vendor_id": "vendor_b_calder"}).json()
    r = s["revisions"]["vendor_b_calder"]
    assert not r["checked"] and r["result"]["documents"]["counts"]["substitutions"] == 1
    assert c.post("/api/revision/compare", json={"vendor_id": "vendor_a_northbridge"}).status_code == 400
    assert c.post("/api/revision/check", json={"vendor_id": "vendor_b_calder"}).status_code == 400   # no key
    assert c.post("/api/revision/adopt", json={"vendor_id": "vendor_b_calder"}).status_code == 400   # not checked
    # a sign-off on the current submittal, then the paid check (model faked) and the switch to revision B
    keep = next(f["requirement"]["req_id"] for f in s["compliance"]["vendor_b_calder"]["result"]["findings"]
                if f["status"] == "complies" and f["requirement"]["req_id"] != "R-2.2.A-1")
    c.post("/api/review", json={"kind": "compliance", "vendor_id": "vendor_b_calder", "item": keep,
                                "reviewer": "Asha Rao", "action": "accept"})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    seen = {}

    def fake_run(spec, subs, vendor, package, reqs, llm=None, include_eligibility=False):
        seen.update(subs=subs, n=len(reqs))
        return _new(_old())

    monkeypatch.setattr(server_mod.api, "run_compliance", fake_run)
    s = c.post("/api/revision/check", json={"vendor_id": "vendor_b_calder"}).json()
    assert seen["subs"][0].endswith("vendor_b_calder_rev_b.md") and seen["n"] == 32   # the same requirement list
    r = s["revisions"]["vendor_b_calder"]
    assert r["checked"] and r["result"]["counts"]["resolved"] == 3
    assert [d["item"] for d in r["result"]["carried_decisions"]] == [keep]
    s = c.post("/api/revision/adopt", json={"vendor_id": "vendor_b_calder"}).json()
    v = next(x for x in s["project"]["vendors"] if x["vendor_id"] == "vendor_b_calder")
    assert v["submittal"].endswith("vendor_b_calder_rev_b.md") and v["previous_submittal"].endswith("vendor_b_calder.md")
    assert "revision" not in v and "vendor_b_calder" not in s["revisions"] and s["leveling_stale"]
    assert s["compliance"]["vendor_b_calder"]["result"]["recommendation"] == "approve_as_noted"
    assert s["reviews"]["compliance"]["vendor_b_calder"]["reviewers"] == ["Asha Rao"]


def test_app_upload_and_remove_a_resubmittal(tmp_path):
    from starlette.testclient import TestClient

    from procura.ui.server import build_app

    c = TestClient(build_app(ROOT / "demo/project_alpha.json", uploads_root=tmp_path))
    spec = ROOT / "data/project_alpha/spec/262413_switchboards.md"
    c.post("/api/upload/project", data={"name": "Mine"}, files={"spec": (spec.name, spec.read_bytes())})
    c.post("/api/upload/vendor", data={"name": "Calder"}, files={"submittal": (REV_A.name, REV_A.read_bytes())})
    s = c.post("/api/upload/vendor_revision", data={"vendor_id": "calder"},
               files={"revision": (REV_B.name, REV_B.read_bytes())}).json()
    v = s["project"]["vendors"][0]
    saved = Path(v["revision"]) if Path(v["revision"]).is_absolute() else ROOT / v["revision"]
    assert saved.exists() and saved.name == "calder_rev2.md"
    s = c.post("/api/revision/compare", json={"vendor_id": "calder"}).json()
    assert s["revisions"]["calder"]["result"]["documents"]["counts"]["changed"] == 4
    assert c.post("/api/upload/vendor_revision", data={"vendor_id": "calder"}).status_code == 400  # no file
    s = c.post("/api/upload/vendor_revision", data={"vendor_id": "calder", "mode": "none"}).json()
    assert "revision" not in s["project"]["vendors"][0] and "calder" not in s["revisions"]

"""Named reviewer decisions and the Excel export: no model calls."""

from __future__ import annotations

import copy
import json
import zipfile
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from procura import api, cli, reviews
from procura.ui.server import ROOT, build_app

SNAP = ROOT / "demo" / "snapshot"


def _env(name: str = "compliance_vendor_a_northbridge.json") -> dict:
    return json.loads((SNAP / name).read_text(encoding="utf-8"))


def _first(env: dict, pred) -> str:
    key = reviews.KINDS[env["specialist"]]["key"]
    return next(key(f) for f in env["result"]["findings"] if pred(f))


def test_decision_rules():
    env = _env()
    open_item = _first(env, lambda f: f["status"] == "needs_review")
    ok_item = _first(env, lambda f: f["status"] == "complies")
    with pytest.raises(reviews.ReviewError, match="name"):
        reviews.make_decision(env, ok_item, "  ", "accept")
    with pytest.raises(reviews.ReviewError, match="nothing to accept"):
        reviews.make_decision(env, open_item, "Asha Rao", "accept")
    with pytest.raises(reviews.ReviewError, match="reason"):
        reviews.make_decision(env, open_item, "Asha Rao", "override", "complies")
    with pytest.raises(reviews.ReviewError, match="final status"):
        reviews.make_decision(env, open_item, "Asha Rao", "override", "needs_review", "why")
    with pytest.raises(reviews.ReviewError, match="No finding"):
        reviews.make_decision(env, "R-nope", "Asha Rao", "accept")
    with pytest.raises(reviews.ReviewError, match="override"):
        reviews.make_decision(env, ok_item, "Asha Rao", "accept", "deviates")
    d = reviews.make_decision(env, ok_item, "  Asha   Rao ", "accept")
    assert d["reviewer"] == "Asha Rao" and d["status"] == d["model_status"] == "complies" and d["at"]


def test_open_items_decide_the_final_recommendation():
    env = _env()
    rv = reviews.reviewed(env, [])
    assert rv["open"] and rv["final_recommendation"] == "pending_review" and not rv["ready_to_sign"]
    decisions = [reviews.make_decision(env, item, "Asha Rao", "override", "deviates", "Sheet shows 50 kA")
                 for item in rv["open"]]
    rv = reviews.reviewed(env, decisions)
    assert rv["open"] == [] and rv["ready_to_sign"] and rv["reviewers"] == ["Asha Rao"]
    assert rv["final_recommendation"] in ("revise_and_resubmit", "approve_as_noted", "needs_review")
    # a later decision on the same item supersedes the earlier one
    later = reviews.make_decision(env, rv["open"] or decisions[0]["item"], "Ben Ode", "override", "complies",
                                  "Confirmed by phone, letter on file")
    rv2 = reviews.reviewed(env, decisions + [later])
    it = next(i for i in rv2["items"] if i["item"] == later["item"])
    assert it["final_status"] == "complies" and it["decision"]["reviewer"] == "Ben Ode"
    assert rv2["reviewers"] == ["Asha Rao", "Ben Ode"]


def test_decision_lapses_when_a_rerun_changes_the_model_status():
    env = _env()
    item = _first(env, lambda f: f["status"] == "complies")
    d = reviews.make_decision(env, item, "Asha Rao", "accept")
    rerun = copy.deepcopy(env)
    next(f for f in rerun["result"]["findings"] if f["requirement"]["req_id"] == item)["status"] = "deviates"
    it = next(i for i in reviews.reviewed(rerun, [d])["items"] if i["item"] == item)
    assert it["decision"] is None and it["final_status"] == "deviates"


def test_prequal_runs_review_too():
    env = _env("prequal_vendor_a_northbridge.json")
    item = env["result"]["findings"][0]["criterion"]["crit_id"]
    d = reviews.make_decision(env, item, "Asha Rao", "override", "fails", "Certificate expired")
    rv = reviews.reviewed(env, [d])
    assert "final_recommendation" not in rv and rv["decided"] == 1
    with pytest.raises(reviews.ReviewError, match="no findings"):
        reviews.make_decision(_env("leveling.json"), "x", "Asha Rao", "accept")


def _saved_run(tmp_path, monkeypatch) -> str:
    monkeypatch.setenv("PROCURA_LOG_DIR", str(tmp_path))
    run_id = "20261207T190812Z-a1b2c3"
    (tmp_path / f"{run_id}.json").write_text(json.dumps(_env()), encoding="utf-8")
    return run_id


def test_saved_run_log_and_bad_run_ids(tmp_path, monkeypatch):
    run_id = _saved_run(tmp_path, monkeypatch)
    item = reviews.reviewed(_env(), [])["open"][0]
    out = api.run_review(run_id, item, "Asha Rao", "override", "missing", "Not in the submittal")
    assert "error" not in out and item not in out["open"]
    out = api.run_review(run_id, item, "Ben Ode", "override", "complies", "Found on drawing E-2")
    log = (tmp_path / f"{run_id}.reviews.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["reviewer"] for x in log] == ["Asha Rao", "Ben Ode"]   # appended, never rewritten
    assert api.run_review(run_id)["decided"] == 1
    assert "error" in api.run_review(run_id, item, "", "accept")
    for bad in ("../../etc/passwd", "20261207T190812Z-a1b2c3/../x", ""):
        assert "not a run id" in api.run_review(bad)["error"]


def _cells(xlsx: Path) -> dict[str, str]:
    """sheet xml name -> text, read with nothing but zipfile."""
    with zipfile.ZipFile(xlsx) as z:
        return {n: z.read(n).decode("utf-8") for n in z.namelist()}


def test_excel_export(tmp_path, monkeypatch):
    run_id = _saved_run(tmp_path, monkeypatch)
    env = _env()
    item = reviews.reviewed(env, [])["open"][0]
    api.run_review(run_id, item, "Asha Rao", "override", "deviates", "=HYPERLINK(\"x\") 50 kA only")
    out = api.run_export_review(run_id, str(tmp_path / "out" / "review.xlsx"))
    assert "error" not in out and Path(out["path"]).exists()
    parts = _cells(Path(out["path"]))
    assert {"xl/workbook.xml", "xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml", "xl/worksheets/sheet3.xml",
            "xl/styles.xml", "[Content_Types].xml"} <= set(parts)
    findings = parts["xl/worksheets/sheet2.xml"]
    assert "Asha Rao" in findings and item in findings and "<f>" not in findings
    assert "&apos;=HYPERLINK" in findings or "'=HYPERLINK" in findings   # a reason is never a formula
    assert findings.count("<row ") == len(env["result"]["findings"]) + 1
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.load_workbook(out["path"])
    assert wb.sheetnames == ["Summary", "Findings", "Decision log"]
    ws = wb["Findings"]
    head = [c.value for c in ws[1]]
    row = next(r for r in ws.iter_rows(min_row=2, values_only=True) if r[0] == item)
    assert row[head.index("Reviewer")] == "Asha Rao" and row[head.index("Final status")] == "deviates"
    assert row[head.index("Model status")] == "needs_review"
    assert ws.freeze_panes == "A2" and ws.auto_filter.ref
    assert wb["Decision log"].max_row == 2


def test_cli_review_and_export(tmp_path, monkeypatch, capsys):
    run_id = _saved_run(tmp_path, monkeypatch)
    item = reviews.reviewed(_env(), [])["open"][0]
    assert cli.main(["review", run_id, "--item", item, "--reviewer", "Asha Rao", "--override", "complies"]) == 1
    assert "reason" in capsys.readouterr().out
    assert cli.main(["review", run_id, "--item", item, "--reviewer", "Asha Rao", "--override", "complies",
                     "--reason", "Drawing E-2 shows it"]) == 0
    capsys.readouterr()
    assert cli.main(["export", run_id, "--out", str(tmp_path / "r.xlsx")]) == 0
    assert (tmp_path / "r.xlsx").exists()


def test_ui_review_and_download():
    c = TestClient(build_app(ROOT / "demo" / "project_alpha.json"))
    s = c.post("/api/replay").json()
    vid = "vendor_a_northbridge"
    rv = s["reviews"]["compliance"][vid]
    item = rv["open"][0]
    r = c.post("/api/review", json={"kind": "compliance", "vendor_id": vid, "item": item, "reviewer": "Asha Rao",
                                    "action": "accept"})
    assert r.status_code == 400 and "nothing to accept" in r.json()["error"]
    s = c.post("/api/review", json={"kind": "compliance", "vendor_id": vid, "item": item, "reviewer": "Asha Rao",
                                    "action": "override", "status": "deviates", "reason": "50 kA only"}).json()
    after = s["reviews"]["compliance"][vid]
    assert item not in after["open"] and after["reviewers"] == ["Asha Rao"]
    x = c.get("/api/export", params={"kind": "compliance", "vendor_id": vid})
    assert x.status_code == 200 and x.content[:2] == b"PK"
    assert "attachment" in x.headers["content-disposition"]
    assert c.get("/api/export", params={"kind": "compliance", "vendor_id": "nobody"}).status_code == 400
    # another visitor never sees this session's decisions
    other = TestClient(build_app(ROOT / "demo" / "project_alpha.json")).post("/api/replay").json()
    assert other["reviews"]["compliance"][vid]["decided"] == 0
    # a new replay starts the review fresh
    assert c.post("/api/replay").json()["reviews"]["compliance"][vid]["decided"] == 0

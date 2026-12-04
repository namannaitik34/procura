"""Hosted mode: separate sessions per visitor, and an access code in front of anything that costs money."""

from starlette.testclient import TestClient

import procura.ui.server as server_mod
from procura.ui.server import ROOT, build_app

PROJECT = ROOT / "demo" / "project_alpha.json"
SPEC = ROOT / "data" / "project_beta" / "spec" / "263213_engine_generators.md"


def _upload(client):
    return client.post("/api/upload/project", data={"name": "Visitor project"},
                       files={"spec": ("spec.md", SPEC.read_bytes())})


def test_each_visitor_has_their_own_session(tmp_path):
    app = build_app(PROJECT, uploads_root=tmp_path, access_code="")
    alice, bob = TestClient(app), TestClient(app)
    assert _upload(alice).json()["source"] == "upload"
    assert bob.get("/api/state").json()["source"] == "demo"      # Bob never sees Alice's project
    assert alice.get("/api/state").json()["source"] == "upload"  # Alice keeps hers (cookie)
    assert bob.post("/api/replay").json()["mode"] == "replay"
    assert alice.get("/api/state").json()["mode"] == "empty"


def test_access_code_guards_uploads_and_live_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    called = []
    monkeypatch.setattr(server_mod.api, "run_compliance", lambda *a: called.append(a))
    c = TestClient(build_app(PROJECT, uploads_root=tmp_path, access_code="judges-2026"))

    s = c.get("/api/state").json()
    assert s["locked"] is True
    # public: the recorded demo and its documents
    assert c.post("/api/replay").json()["mode"] == "replay"
    assert c.get("/api/doc", params={"id": "vendor_b_calder"}).status_code == 200
    # guarded: uploads and paid runs
    r = _upload(c)
    assert r.status_code == 403 and r.json()["locked"]
    assert c.post("/api/run/compliance", json={"vendor_id": "vendor_b_calder"}).status_code == 403
    assert c.post("/api/run/leveling").status_code == 403
    assert not called and not (tmp_path / "uploads").exists()

    assert c.post("/api/unlock", json={"code": "wrong"}).status_code == 403
    assert c.post("/api/unlock", json={"code": "judges-2026"}).json()["locked"] is False
    assert _upload(c).status_code == 200


def test_too_many_wrong_codes_are_throttled(tmp_path):
    c = TestClient(build_app(PROJECT, uploads_root=tmp_path, access_code="right"))
    codes = [c.post("/api/unlock", json={"code": f"guess{i}"}).status_code for i in range(22)]
    assert codes[:20] == [403] * 20 and codes[20:] == [429, 429]
    assert c.post("/api/unlock", json={"code": "right"}).status_code == 429  # even the right one, until it cools down


def test_no_code_means_open_like_before(tmp_path, monkeypatch):
    monkeypatch.delenv("PROCURA_ACCESS_CODE", raising=False)
    c = TestClient(build_app(PROJECT, uploads_root=tmp_path))
    assert c.get("/api/state").json()["locked"] is False
    assert _upload(c).status_code == 200


def test_every_form_handler_in_the_page_script_exists():
    # A submit handler that calls a function the script no longer defines fails silently in the
    # browser (the access-code form once did exactly this), so check each one is defined.
    import re
    js = (ROOT / "procura" / "ui" / "static" / "app.js").read_text(encoding="utf-8")
    called = set(re.findall(r"ev\.preventDefault\(\);\s*(\w+)\(", js))
    assert "unlock" in called
    missing = [f for f in called if not re.search(rf"function\s+{f}\s*\(", js)]
    assert not missing, f"handlers call undefined functions: {missing}"

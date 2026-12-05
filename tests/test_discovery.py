"""Product and vendor discovery on the local library, with a scripted model that makes the mistakes real models make
(a quote that is not on the page, a company that does not exist, an excluded maker)."""

import asyncio
import json
import re

from procura import api
from procura.llm import Usage
from procura.web import LIBRARY_DIR, LocalLibrary
from tests.conftest import DATA

SPEC = str(DATA / "spec" / "262413_switchboards.md")
REQS = json.loads((DATA.parents[1] / "demo" / "snapshot" / "requirements.json").read_text(encoding="utf-8"))
REQS = REQS["result"]["requirements"] if "result" in REQS else REQS
KEEP = {"R-2.2.B-1", "R-2.2.C-1", "R-2.3.A-2", "R-2.8.A-1", "R-1.3.B-1"}  # R-1.3.B-1 (shop drawings) is not Part 2
SUBSET = [r for r in REQS if r["req_id"] in KEEP]


class Scripted:
    """Answers by a function of (task, prompt); counts calls like the real client."""

    def __init__(self, fn):
        self.fn = fn
        self.usage = Usage(model="fake")

    def parse(self, *, system, user, schema, task):
        self.usage.calls += 1
        self.usage.log.append({"task": task})
        return schema.model_validate(self.fn(task, user))


def _ev(req_id, status, quote=None, value=None, page=1, doc=None):
    return {"req_id": req_id, "status": status, "submitted_value": value, "evidence_doc_id": doc,
            "evidence_page": page if quote else None, "evidence_quote": quote, "explanation": "."}


def _doc_id(user):
    return re.search(r'<document doc_id="([^"]+)"', user).group(1)


def product_model(task, user):
    if task == "product_queries":
        return {"queries": ["4000 A 480 V switchboard fully rated 65 kA data sheet"]}
    if task.startswith("identify_"):
        if "Harlow Electric - HX" in user:
            return {"is_product_data": True, "manufacturer": "Harlow Electric", "product": "HX Series",
                    "quote": "Harlow Electric - HX Series Power Distribution Switchboard", "page": 1}
        if "Danforth" in user:
            return {"is_product_data": True, "manufacturer": "Danforth Power Equipment", "product": "DPS-4000",
                    "quote": "Danforth Power Equipment - DPS-4000 Distribution Switchboard", "page": 1}
        if "Kestrel" in user:
            return {"is_product_data": True, "manufacturer": "Kestrel Controls", "product": "KS-1",
                    "quote": "Kestrel Controls - KS-1 Switchboard", "page": 1}
        if "Westmark" in user:
            return {"is_product_data": True, "manufacturer": "Westmark Switchgear Co.", "product": "WSB-4000",
                    "quote": "Westmark Switchgear Co. - WSB-4000 Switchboard", "page": 1}
        return {"is_product_data": False, "why_not": "cable tray, not a switchboard"}
    d = _doc_id(user)
    if "Harlow" in task:
        return {"evaluations": [
            _ev("R-2.2.B-1", "complies", "Main bus continuous rating: 4000 A", "4000 A", doc=d),
            _ev("R-2.2.C-1", "complies", "65 kA symmetrical at 480 V, fully rated", "65 kA", doc=d),
            _ev("R-2.3.A-2", "complies", "No aluminum bus is offered.", doc=d),
            _ev("R-2.8.A-1", "complies", "Certified to ICC-ES AC156 with component importance factor Ip = 1.5",
                "Ip = 1.5", page=2, doc=d)]}
    if "Danforth" in task:
        return {"evaluations": [
            _ev("R-2.2.B-1", "complies", "Main bus: 4000 A continuous.", "4000 A", doc=d),
            # the model calls 50 kA compliant; the code re-checks the number against >= 65 kA
            _ev("R-2.2.C-1", "complies", "Short-circuit rating: 50 kA symmetrical at 480 V", "50 kA", doc=d),
            _ev("R-2.3.A-2", "deviates", "Bus: aluminum, tin-plated, standard.", doc=d),
            _ev("R-2.8.A-1", "missing")]}
    if "Kestrel" in task:
        return {"evaluations": [
            _ev("R-2.2.B-1", "complies", "Main bus: 4000 A continuous at 40 deg C ambient.", "4000 A", doc=d),
            _ev("R-2.2.C-1", "complies", "65 kA symmetrical at 480 V, fully rated.", "65 kA", doc=d),
            _ev("R-2.3.A-2", "complies", "Aluminum bus not offered.", doc=d),
            _ev("R-2.8.A-1", "missing")]}
    raise AssertionError(f"unexpected task {task}")


def _products(fn=product_model, **kw):
    llm = Scripted(fn)
    out = api.run_product_discovery(SPEC, "4000 A 480 V switchboard", "Westmark Switchgear Co. WSB-4000",
                                    ["Westmark Switchgear"], SUBSET, llm=llm,
                                    searcher=LocalLibrary(LIBRARY_DIR / "products"), **kw)
    return out, llm


def test_products_ranked_with_reasons_and_unavailable_maker_left_out():
    out, _ = _products(max_candidates=5)
    r = out["result"]
    names = [c["manufacturer"] for c in r["candidates"]]
    assert names == ["Harlow Electric", "Kestrel Controls", "Danforth Power Equipment"]
    harlow, kestrel, danforth = r["candidates"]
    assert harlow["verdict"] == "likely_equivalent" and harlow["counts"]["meets"] == 4
    assert kestrel["verdict"] == "unconfirmed"
    assert [x["req_id"] for x in kestrel["not_shown"]] == ["R-2.8.A-1"]
    assert danforth["verdict"] == "falls_short"
    assert [x["req_id"] for x in danforth["falls_short"]] == ["R-2.3.A-2"]
    # the model called 50 kA compliant; the unit check disagrees, so a person is asked instead of trusting it
    check = {x["req_id"]: x["why"] for x in danforth["to_check"]}
    assert "R-2.2.C-1" in check and "says 'deviates'" in check["R-2.2.C-1"]
    reasons = {s["url"]: s["reason"] for s in r["skipped"]}
    assert "unavailable manufacturer" in reasons["library:westmark_wsb4000.md"]
    assert "not a product data sheet" in reasons["library:brightline_cable_tray.md"]
    # only Part 2 product lines are checked against a data sheet; shop drawings are submittal paperwork
    assert "R-1.3.B-1" not in r["requirements_checked"]
    assert out["needs_human"] and any("substitution" in x for x in out["human_review_reasons"])
    assert out["meta"]["web_searches"] == 1 and all(s["verified"] for s in out["sources"])
    assert r["recommendation"].startswith("Ask Harlow Electric")


def test_product_identity_quote_not_on_the_page_is_dropped():
    def lying(task, user):
        if task.startswith("identify_") and "Kestrel" in user:
            return {"is_product_data": True, "manufacturer": "Kestrel Controls", "product": "KS-1",
                    "quote": "Kestrel Controls KS-1, 85 kA fully rated", "page": 1}
        return product_model(task, user)

    out, _ = _products(lying, max_candidates=5)
    assert "Kestrel Controls" not in [c["manufacturer"] for c in out["result"]["candidates"]]
    assert any("could not be confirmed" in s["reason"] for s in out["result"]["skipped"])


def test_products_stop_at_max_candidates():
    out, llm = _products(max_candidates=1)
    assert [c["manufacturer"] for c in out["result"]["candidates"]] == ["Harlow Electric"]
    assert llm.usage.calls == 3  # queries + one identify + one compliance check


def vendor_model(task, user):
    if task == "vendor_queries":
        return {"queries": ["UL 891 switchboard manufacturers Texas", "switchboard contractors Texas members"]}
    ids = dict(re.findall(r'<document doc_id="([^"]+)" title="([^"]+)"', user))
    dirx = next(d for d, t in ids.items() if "Directory" in t)
    mem = next(d for d, t in ids.items() if "Member list" in t)
    about = next(d for d, t in ids.items() if "About us" in t)
    return {"companies": [
        {"name": "Harlow Electric", "doc_id": dirx, "page": 1, "name_quote": "Harlow Electric** - Fort Worth, Texas",
         "capability": "UL 891 switchboard manufacturer",
         "capability_quote": "Manufacturer of UL 891 switchboards and panelboards", "location": "Fort Worth, Texas",
         "location_quote": "Fort Worth, Texas", "website": "www.harlowelectric.example",
         "must_have": [{"term": "UL 891", "quote": "Manufacturer of UL 891 switchboards"}]},
        {"name": "Pecos Switchgear Services", "doc_id": mem, "page": 1, "name_quote": "Pecos Switchgear Services",
         "capability": "UL 891 switchboards", "capability_quote": "UL 891 switchboards, switchgear retrofit",
         "location": "San Antonio, TX", "location_quote": "San Antonio, TX",
         "must_have": [{"term": "UL 891", "quote": "UL 891 switchboards, switchgear retrofit"}]},
        {"name": "Pecos Switchgear Services", "doc_id": about, "page": 1,
         "name_quote": "Pecos Switchgear Services has assembled UL 891 switchboards",
         "capability": "assembles switchboards", "capability_quote": "builds 480 V switchboards up to 4000 A and 65 kA",
         "location": "San Antonio, Texas", "location_quote": "in San Antonio, Texas since 2004",
         "must_have": [{"term": "UL 891", "quote": "has assembled UL 891 switchboards in San Antonio"}]},
        {"name": "Redline Electrical Contractors", "doc_id": mem, "page": 1,
         "name_quote": "Redline Electrical Contractors", "capability": "installs switchboards",
         "capability_quote": "Electrical contractor: switchboard installation, NETA testing",
         "location": "Houston, Texas", "location_quote": "Houston, Texas", "must_have": []},
        # an existing bidder: the buyer asked to leave it out
        {"name": "Northbridge Electric Mfg.", "doc_id": dirx, "page": 1, "name_quote": "Northbridge Electric Mfg.",
         "capability": "switchboards", "capability_quote": "Switchboards and switchgear manufacturer"},
        # invented by the model: not on any page
        {"name": "Alamo Switchboard Works", "doc_id": dirx, "page": 1,
         "name_quote": "Alamo Switchboard Works - El Paso, Texas", "capability": "switchboards",
         "capability_quote": "UL 891 switchboards since 1979"},
        # real name, but the capability quote is made up
        {"name": "Bluebonnet Lighting Supply", "doc_id": dirx, "page": 1, "name_quote": "Bluebonnet Lighting Supply",
         "capability": "switchboards", "capability_quote": "Bluebonnet builds UL 891 switchboards"},
    ]}


def test_vendors_verified_merged_ranked_and_inventions_dropped():
    llm = Scripted(vendor_model)
    out = api.run_vendor_discovery("UL 891 switchboard manufacturers and assemblers", "Texas", ["UL 891"],
                                   ["Northbridge Electric Mfg."], llm=llm,
                                   searcher=LocalLibrary(LIBRARY_DIR / "vendors"))
    r = out["result"]
    names = [v["name"] for v in r["vendors"]]
    assert names == ["Pecos Switchgear Services", "Harlow Electric", "Redline Electrical Contractors"]
    pecos, harlow, redline = r["vendors"]
    assert pecos["sources_count"] == 2 and pecos["region_confirmed"] and pecos["must_have"] == {"UL 891": True}
    assert harlow["website"] == "www.harlowelectric.example" and harlow["status"] == "fits"
    assert redline["status"] == "check" and redline["gaps"] == ["not shown on the pages: UL 891"]
    assert "pre-qualification" in redline["next_step"]
    dropped = {d["name"]: d["reason"] for d in r["dropped"]}
    assert "Alamo Switchboard Works" in dropped and "Bluebonnet Lighting Supply" in dropped
    assert "Northbridge Electric Mfg." not in names + list(dropped)
    assert out["needs_human"] and all(s["verified"] for s in out["sources"])
    assert llm.usage.calls == 2 and r["pages_read"] == 3


def test_library_search_ranks_matching_files_and_skips_readme():
    lib = LocalLibrary(LIBRARY_DIR)
    hits = lib.search("UL 891 switchboard 65 kA", max_results=10)
    assert hits and not any("README" in h.url for h in hits)
    assert "cable_tray" not in hits[0].url


def test_mcp_registers_discovery_tools():
    from procura.server import server

    names = {t.name for t in asyncio.run(server.list_tools())}
    assert {"find_equivalent_products", "find_new_suppliers"} <= names


def test_web_app_runs_discovery_reuses_requirements_and_serves_the_pages(tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    import procura.ui.server as srv
    from procura.ui.server import ROOT, build_app

    monkeypatch.setenv("PROCURA_BACKEND", "local")  # live runs allowed without a cloud key
    seen = {}

    real = api.run_product_discovery

    def fake_products(spec, item, unavailable, exclude, reqs, max_c, library, package):
        seen.update(item=item, exclude=exclude, reqs=reqs, library=library, max=max_c)
        return real(SPEC, item, unavailable, exclude, SUBSET, max_c, llm=Scripted(product_model),
                    searcher=LocalLibrary(LIBRARY_DIR / "products"))

    monkeypatch.setattr(srv.api, "run_product_discovery", fake_products)
    c = TestClient(build_app(ROOT / "demo" / "project_alpha.json", uploads_root=tmp_path, access_code=""))
    st = c.get("/api/state").json()
    assert st["discovery"]["exclude_makers"] == ["Westmark Switchgear"] and st["can"]["discovery"]
    c.post("/api/replay")
    st = c.post("/api/run/products", json={"item": "4000 A switchboard", "exclude": "Westmark, Acme",
                                           "max": 9, "where": "web"}).json()
    assert seen["exclude"] == ["Westmark", "Acme"] and seen["reqs"]  # recorded requirements reused, no extraction
    assert seen["library"] is None and seen["max"] == 5  # the web was asked for; at most 5 candidates
    cand = st["products"]["result"]["candidates"][0]
    page = c.get("/api/doc", params={"id": cand["doc_id"]}).json()
    assert "Harlow" in page["title"] and page["pages"]
    assert c.post("/api/run/products", json={"item": ""}).status_code == 400

    monkeypatch.setenv("PROCURA_BACKEND", "anthropic")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert c.post("/api/run/suppliers", json={"trade": "x"}).status_code == 400  # no model: refused, nothing run

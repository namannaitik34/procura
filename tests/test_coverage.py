"""Spec coverage: every normative paragraph is matched to a requirement or listed for a person."""

from __future__ import annotations

import json
from pathlib import Path

from procura.coverage import split_paragraphs, spec_coverage
from procura.ingest import load_document

ROOT = Path(__file__).resolve().parents[1]
SPEC = """=== PAGE 1 ===
SECTION 26 24 13 - SWITCHBOARDS
PART 1 - GENERAL
1.1 SUMMARY
A. Section includes switchboards.
1.2 SUBMITTALS
A. Product data for each switchboard.
PART 2 - PRODUCTS
2.1 MANUFACTURERS
A. Provide products by one of the following:
1. Maker One.
2. Maker Two.
2.2 RATINGS
A. Short-circuit current rating not less than 65 kA.
B. Comply with the following standards:
1. UL 891.
2. NEMA PB 2.
=== PAGE 2 ===
C. Bus: copper, tin-plated,
continued on the next line.
PART 3 - EXECUTION
3.1 INSTALLATION
A. Install on a concrete pad.
END OF SECTION
"""


def _reqs(*pairs, op="present"):
    return [{"req_id": f"R-{s}", "section": s, "text": t, "operator": op} for s, t in pairs]


def _spec(tmp_path):
    (tmp_path / "s.md").write_text(SPEC, encoding="utf-8")
    return load_document(tmp_path / "s.md")


def test_paragraphs_and_kinds(tmp_path):
    kinds = {p.label: p.kind for p in split_paragraphs(_spec(tmp_path))}
    assert kinds["PART 2"] == "heading" and kinds["2.2"] == "heading"
    assert kinds["1.1.A"] == "informative"          # "Section includes": no obligation
    assert kinds["1.2.A"] == "normative"            # under SUBMITTALS
    assert kinds["2.1.A"] == "lead_in" and kinds["2.2.B"] == "lead_in"
    assert kinds["2.2.B.2"] == "normative" and kinds["3.1.A"] == "execution"
    c = next(p for p in split_paragraphs(_spec(tmp_path)) if p.label == "2.2.C")
    assert c.text.endswith("continued on the next line.") and c.page == 2


def test_dropped_list_item_is_listed(tmp_path):
    reqs = _reqs(("1.2.A", "Product data for each switchboard."), ("2.2.A", "not less than 65 kA"),
                 ("2.2.B.1", "UL 891."), ("2.2.C", "copper, tin-plated"))
    reqs += _reqs(("2.1.A", "Provide products by one of the following:"), op="in")
    cov = spec_coverage(_spec(tmp_path), reqs)
    assert [u["label"] for u in cov["uncovered"]] == ["2.2.B.2"]   # NEMA PB 2 was dropped: listed, not hidden
    assert cov["covered"] == cov["normative"] - 1
    assert "2.2.B.2" in cov["statement"] and cov["requirements_not_placed"] == []
    # the 'in' requirement on the lead-in covers both makers
    m = {x["label"]: x["covered_by"] for x in cov["map"]}
    assert m["2.1.A.1"] == m["2.1.A.2"] == ["R-2.1.A"]


def test_short_quote_placed_by_section(tmp_path):
    reqs = _reqs(("2.2.A", "65 kA"), ("2.2.B.1", "UL 891."))
    m = {x["label"]: x["covered_by"] for x in spec_coverage(_spec(tmp_path), reqs)["map"]}
    assert m["2.2.A"] == ["R-2.2.A"]


def test_recorded_demo_extractions_cover_the_spec():
    for spec, snap, gaps in (("data/project_alpha/spec/262413_switchboards.md", "demo/snapshot/requirements.json", []),
                             ("data/project_beta/spec/263213_engine_generators.md",
                              "demo/snapshot_beta/requirements.json", ["1.1.A"])):
        reqs = json.loads((ROOT / snap).read_text(encoding="utf-8"))["result"]["requirements"]
        cov = spec_coverage(load_document(ROOT / spec), reqs)
        assert [u["label"] for u in cov["uncovered"]] == gaps
        assert cov["requirements_not_placed"] == []


def test_deep_items_and_editor_notes(tmp_path):
    (tmp_path / "g.md").write_text(
        "=== PAGE 1 ===\nPART 2 - PRODUCTS\n2.02 SYSTEM\nR. Generator Set:\n1. Type: Diesel.\n"
        "~~~~~ PROJECT NOTE ~~~~~~\nPOWER RATING TO BE STANDBY.\n~~~ END OF PROJECT NOTE ~~~~\n"
        "2. Power Rating: standby.\n4. Main Line Circuit Breaker:\nd. Features:\n1) Shunt trip.\n"
        "5. Nameplates: for each component.\n", encoding="utf-8")
    paras = {p.label: p.text for p in split_paragraphs(load_document(tmp_path / "g.md"))}
    assert paras["2.02.R.1"] == "1. Type: Diesel."                 # the editor's note is not glued on
    assert paras["2.02.R.4.d.1"] == "1) Shunt trip."               # "1)" is a level below "d."
    assert "2.02.R.5" in paras and not any("POWER RATING" in t for t in paras.values())

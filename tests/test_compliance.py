"""Compliance specialist with a fake LLM that makes the mistakes real models make."""

import json

import pytest

from procura import api
from tests.conftest import FakeLLM

EXTRACTION = {
    "requirements": [
        {"section": "2.2.C", "page": 2, "attribute": "short-circuit current rating", "operator": ">=",
         "value": "65 kA", "critical": True,
         "quote": "Short-circuit current rating: fully rated, not less than 65 kA symmetrical at 480 V."},
        {"section": "2.3.A", "page": 2, "attribute": "bus material", "operator": "text", "value": "copper",
         "critical": True, "quote": "Aluminum bus is not acceptable."},
        {"section": "2.4.B", "page": 2, "attribute": "overall height", "operator": "<=", "value": "90 inches",
         "critical": True,
         "quote": "Overall height shall not exceed 90 inches including lifting provisions"},
        {"section": "2.8.A", "page": 3, "attribute": "seismic certification", "operator": "present",
         "value": None, "critical": True,
         "quote": "The certificate shall be included in the action submittal."},
        # hallucinated requirement: not in the spec
        {"section": "2.9.A", "page": 3, "attribute": "paint", "operator": "text", "value": "ANSI 61",
         "critical": False, "quote": "Switchboards shall be painted ANSI 61 gray."},
    ]
}


def _ev(req_id, status, value, doc, page, quote, why="."):
    return {"req_id": req_id, "status": status, "submitted_value": value, "evidence_doc_id": doc,
            "evidence_page": page, "evidence_quote": quote, "explanation": why}


def test_vendor_b_catches_deviations_and_model_errors(data_dir):
    doc = "vendor_b_calder"
    llm = FakeLLM({
        "extract_requirements": EXTRACTION,
        "evaluate_": {"evaluations": [
            _ev("R-2.2.C-1", "deviates", "50 kA", doc, 2, "Short circuit rating: 50 kA symmetrical at 480 V"),
            _ev("R-2.3.A-1", "deviates", "aluminum", doc, 2, "Bus material: aluminum, tin-plated"),
            # model error 1: wrong verdict AND wrong page
            _ev("R-2.4.B-1", "complies", "92 in", doc, 3, "Overall height: 92 in (including lifting eyes)"),
            # model error 2: invented evidence
            _ev("R-2.8.A-1", "complies", None, doc, 3, "Seismic certificate CPS-SC-1 attached"),
        ]},
    })
    out = api.run_compliance(str(data_dir / "spec" / "262413_switchboards.md"),
                             [str(data_dir / "submittals" / f"{doc}.md")], vendor="Calder", llm=llm)
    rep = out["result"]
    f = {x["requirement"]["section"]: x for x in rep["findings"]}

    # hallucinated requirement dropped and reported
    assert "2.9.A" not in f
    assert any("2.9.A" in r for r in out["human_review_reasons"])

    # true deviation, confirmed by unit-normalised numeric check
    assert f["2.2.C"]["status"] == "deviates"
    assert f["2.2.C"]["evidence_level"] == "normalized"
    assert f["2.2.C"]["evidence"][0]["verified"] and f["2.2.C"]["evidence"][0]["page"] == 2

    assert f["2.3.A"]["status"] == "deviates" and f["2.3.A"]["confidence"] == 0.96

    # model said complies, code says 92 in > 90 in -> flagged, page corrected 3 -> 2
    assert f["2.4.B"]["status"] == "needs_review" and f["2.4.B"]["needs_human"]
    assert f["2.4.B"]["evidence"][0]["page"] == 2
    assert "unit-normalised check says 'deviates'" in f["2.4.B"]["explanation"]

    # invented evidence never accepted
    assert f["2.8.A"]["status"] == "needs_review" and not f["2.8.A"]["evidence"][0]["verified"]

    assert rep["recommendation"] in ("revise_and_resubmit", "needs_review")
    assert out["needs_human"] is True
    assert out["run_id"]


def test_vendor_c_normalised_units_comply(data_dir):
    doc = "vendor_c_westmark"
    llm = FakeLLM({
        "extract_requirements": {"requirements": EXTRACTION["requirements"][:1]},
        "evaluate_": {"evaluations": [
            _ev("R-2.2.C-1", "complies", "65,000 A", doc, 2,
                "Withstand / interrupting: 65,000 A RMS symmetrical at 480 V, fully rated"),
        ]},
    })
    out = api.run_compliance(str(data_dir / "spec" / "262413_switchboards.md"),
                             [str(data_dir / "submittals" / f"{doc}.md")], vendor="Westmark", llm=llm)
    f = out["result"]["findings"][0]
    assert f["status"] == "complies" and f["evidence_level"] == "normalized" and f["confidence"] >= 0.9
    assert out["result"]["recommendation"] == "approve"
    # the fake extraction kept 1 requirement of a 23-paragraph spec: the coverage proof catches the gap
    cov = out["result"]["coverage"]
    assert cov["covered"] == 1 and cov["normative"] > 20 and "2.2.C" not in [u["label"] for u in cov["uncovered"]]
    assert out["needs_human"] is True
    assert [r for r in out["human_review_reasons"] if not r.startswith("Spec coverage:")] == []


def test_requirements_reuse_skips_extraction(data_dir):
    doc = "vendor_a_northbridge"
    spec = str(data_dir / "spec" / "262413_switchboards.md")
    first = api.run_extract_requirements(spec, llm=FakeLLM({"extract_requirements": EXTRACTION}))
    reqs = first["result"]["requirements"]
    assert len(reqs) == 4 and first["needs_human"]  # 1 rejected

    llm = FakeLLM({"evaluate_": {"evaluations": [
        _ev("R-2.2.C-1", "complies", "100 kA", doc, 2, "100 kA symmetrical at 480 V, fully rated"),
    ]}})
    out = api.run_compliance(spec, [str(data_dir / "submittals" / f"{doc}.md")], "Northbridge",
                             requirements=reqs, llm=llm)
    assert llm.usage.calls == 1  # no re-extraction
    statuses = {x["requirement"]["section"]: x["status"] for x in out["result"]["findings"]}
    assert statuses["2.2.C"] == "complies"
    assert statuses["2.3.A"] == "needs_review"  # model returned nothing for it -> never silently passed


def test_reworded_text_value_with_verified_quote_complies(data_dir):
    """Regression from the first real-model eval: a reworded text value must not downgrade a verified quote,
    while a numeric value that is not in the quote still must."""
    doc = "vendor_a_northbridge"
    spec_req = {"section": "2.8.A", "page": 3, "attribute": "seismic certification", "operator": "==",
                "value": "ICC-ES AC156, Ip = 1.5", "critical": True,
                "quote": "Switchboards shall be seismically certified for the project site per ICC-ES AC156"}
    num_req = EXTRACTION["requirements"][0]  # 2.2.C >= 65 kA
    llm = FakeLLM({
        "extract_requirements": {"requirements": [spec_req, num_req]},
        "evaluate_": {"evaluations": [
            _ev("R-2.8.A-1", "complies", "ICC-ES AC156, Ip = 1.5, SDS up to 2.5 g", doc, 4,
                "Seismic: certified per ICC-ES AC156 shake-table testing, Ip = 1.5, SDS up to 2.5 g."),
            _ev("R-2.2.C-1", "complies", "120 kA", doc, 2, "100 kA symmetrical at 480 V, fully rated"),
        ]},
    })
    out = api.run_compliance(str(data_dir / "spec" / "262413_switchboards.md"),
                             [str(data_dir / "submittals" / f"{doc}.md")], "Northbridge", llm=llm)
    f = {x["requirement"]["section"]: x for x in out["result"]["findings"]}
    assert f["2.8.A"]["status"] == "complies" and f["2.8.A"]["evidence_level"] == "textual"
    assert f["2.2.C"]["status"] == "needs_review"  # "120 kA" is not what the quote says


def test_mcp_server_registers_tools():
    import asyncio

    from procura.server import server

    tools = asyncio.run(server.list_tools())
    names = {t.name for t in tools}
    assert {"extract_spec_requirements", "check_submittal_compliance"} <= names


def test_long_requirement_lists_are_checked_in_batches(data_dir, monkeypatch):
    from procura.specialists import compliance as comp

    monkeypatch.setattr(comp, "EVAL_BATCH", 1)
    reqs = [comp.Requirement.model_validate(r) for r in
            json.loads((data_dir.parents[1] / "demo/snapshot/requirements.json").read_text(encoding="utf-8"))
            ["result"]["requirements"][:3]]
    llm = FakeLLM({"evaluate_": {"evaluations": []}})
    out = api.run_compliance(str(data_dir / "spec" / "262413_switchboards.md"),
                             [str(data_dir / "submittals" / "vendor_c_westmark.md")], vendor="Westmark",
                             requirements=[r.model_dump(mode="json") for r in reqs], llm=llm)
    assert [c["task"] for c in llm.usage.log] == ["evaluate_Westmark_part1", "evaluate_Westmark_part2",
                                                  "evaluate_Westmark_part3"]
    assert len(out["result"]["findings"]) == 3


# Found by the blind run on real spec sheets: tables print the unit in the header and the number alone.
@pytest.mark.parametrize("value,quote,ok", [
    ("2,126 ft/min (648 m/min)", "Piston Speed ft/min (m/min) 2,126 (648)", True),   # Generac 2.03.B.6
    ("24 V DC, negative ground", "Volts (DC) 24", True),                            # Kohler 2.03.D.1
    ("100 kA", "Short circuit rating 100 A", False),     # the number carries a different unit
    ("24 V", "Cylinders 24", False),                     # no unit of the same kind anywhere in the quote
    ("2,126 ft/min", "Piston speed ft/min 2,127", False),
])
def test_value_in_table_quote(value, quote, ok):
    from procura.specialists.compliance import _value_in_quote
    assert _value_in_quote(value, quote) is ok


def test_per_minute_is_a_speed_not_a_length():
    from procura.units import compare, parse_quantities
    assert [q.dimension for q in parse_quantities("2,126 ft/min (648 m/min)")] == ["speed", "speed"]
    assert compare("2250 fpm", "<=", "2,126 ft/min").ok

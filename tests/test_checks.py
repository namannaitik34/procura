"""Code checks added after the blind transformer and UPS runs: tolerance windows, enclosure types, options, and the
spec-coverage PART roles. The cases are the ones those runs got wrong (eval/results/real_*_20261207_*.txt)."""

from __future__ import annotations

import pytest

from procura.checks import check_enclosure, check_window, enclosure_types, is_window, option_only
from procura.coverage import split_paragraphs
from procura.ingest import Document
from procura.schemas import ComplianceStatus, Requirement, Source
from procura.specialists.compliance import _Eval, _finalize

INPUT_V = "Input Voltage Operating Range: Plus or minus 10 percent."
INPUT_F = "Input Frequency Operating Range: 60 Hz. Plus or minus 3 Hz."
OUTPUT_REG = "Plus or minus 1 percent for balanced load, full range of DC input and no load to full load variations."


@pytest.mark.parametrize("req,attr,offered,want", [
    (INPUT_V, "input voltage operating range", "+10%/-15% (480V models)", True),        # Eaton 93PM: wider covers it
    (INPUT_V, "input voltage operating range", "+10%/-15% (480V); +10%/-10% (400V); +15%/-15% (208V)", True),
    (INPUT_V, "input voltage operating range", "+5%/-10%", False),
    (INPUT_V, "input voltage operating range", "±8%", False),
    (INPUT_V, "input voltage operating range", "408-552 V", None),        # Galaxy VS: volts, no nominal to line up
    (INPUT_F, "input frequency operating range", "40-70 Hz", True),       # Galaxy VS
    (INPUT_F, "input frequency operating range", "58-62 Hz", False),
    (INPUT_F, "input frequency operating range", "50/60 Hz", None),       # no tolerance stated
    (OUTPUT_REG, "output voltage regulation", "±1% steady state", True),  # within: narrower or equal meets it
    (OUTPUT_REG, "output voltage regulation", "±2%", False),
    ("Plus or minus 5 percent for 50 percent unbalanced load", "output voltage regulation, unbalanced load",
     "Asymmetrical load ±3%", True),
    ("Input Current Limit: Adjustable to maximum of 125 percent", "input current limit", "125%", None),  # not a window
])
def test_tolerance_windows(req, attr, offered, want):
    assert check_window(req, attr, offered)[0] is want


def test_window_direction_needs_a_clear_word():
    assert is_window(INPUT_V, "input voltage") and is_window(OUTPUT_REG, "output regulation")
    assert not is_window("Plus or minus 1 percent", "")                    # no word to say which way


@pytest.mark.parametrize("req,offered,want", [
    ("Indoor clean, dry locations:  Type 2.", "NEMA3R rated enclosures standard", True),   # the blind-run case
    ("Indoor clean, dry locations:  Type 2.", "NEMA 3R enclosure for indoor or outdoor use", True),
    ("Outdoor locations:  Type 3R.", "NEMA 1", False),
    ("Enclosure: NEMA 250, Type 4X", "NEMA 4", False),                    # 4 lacks corrosion protection
    ("Enclosure: NEMA 250, Type 12", "NEMA 3R", False),                   # 3R lacks dust and oil protection
    ("Enclosure: NEMA 250, Type 1", "NEMA Type 12", True),
    ("Environment Type per NEMA 250: indoor Type 2, outdoor Type 3R", "NEMA 3R", None),  # one per location
    ("Comply with NEMA ST 20.", "NEMA 3R", None),                          # NEMA ST 20 is a standard, not a type
])
def test_enclosure_types(req, offered, want):
    assert check_enclosure(req, offered, offered)[0] is want


def test_enclosure_parsing_skips_standards():
    assert enclosure_types("NEMA ST 20, NEMA 250, NEMA TP 1") == []
    assert enclosure_types("NEMA3R, Type 4X and NEMA 12") == ["3R", "4X", "12"]


def test_options():
    assert option_only("Suitable for wall, floor, or trapeze mounting.", "Wall brackets available for units up to 75 kVA")
    assert option_only("Provide an internal SNMP adapter.", "Optional communication cards")
    assert not option_only("Provide an internal SNMP adapter.", "SNMP adapter included as standard")
    assert not option_only("An extended warranty shall be available.", "Extended warranty available")


# ------------------------------------------------------------------------------------- in the compliance stage

def _doc(text: str) -> Document:
    return Document(doc_id="seller", title="seller", path="seller.md", pages=[text])


def _run(req_text, attr, op, value, status, submitted, quote, page_text=None):
    req = Requirement(req_id="R-1", section="3.03.E", text=req_text, attribute=attr, operator=op, value=value,
                      source=Source(doc_id="spec", page=1, quote=req_text, verified=True))
    ev = _Eval(req_id="R-1", status=status, submitted_value=submitted, evidence_doc_id="seller", evidence_page=1,
               evidence_quote=quote, explanation="model's reason")
    return _finalize(req, ev, {"seller": _doc(page_text or quote)})


def test_wrong_deviation_on_a_wider_window_goes_to_a_person():
    f = _run(INPUT_V, "input voltage operating range", "==", "Plus or minus 10 percent", "deviates",
             "+10%/-15%", "Voltage range: +10%/-15%")
    assert f.status == ComplianceStatus.NEEDS_REVIEW and f.needs_human and "covers" in f.explanation
    f = _run(INPUT_V, "input voltage operating range", "==", "Plus or minus 10 percent", "complies",
             "+10%/-15%", "Voltage range: +10%/-15%")
    assert f.status == ComplianceStatus.COMPLIES and f.evidence_level.value == "normalized"


def test_undecidable_window_deviation_is_not_trusted():
    f = _run(INPUT_V, "input voltage operating range", "==", "Plus or minus 10 percent", "deviates",
             "408-552 V", "Inputvoltagerange(V) 408-552")
    assert f.status == ComplianceStatus.NEEDS_REVIEW


def test_better_enclosure_is_not_a_deviation():
    f = _run("Indoor clean, dry locations:  Type 2.", "enclosure type, indoor", "==", "Type 2", "deviates",
             "NEMA3R", "NEMA3R rated enclosures standard")
    assert f.status == ComplianceStatus.NEEDS_REVIEW and "every protection" in f.explanation


def test_option_is_not_standard():
    f = _run("15 kVA through 75 kVA:  Suitable for wall, floor, or trapeze mounting.", "mounting", "text", None,
             "complies", "Wall brackets available", "Wall brackets available for units up to 75 kVA")
    assert f.status == ComplianceStatus.NEEDS_REVIEW and "option" in f.explanation


def test_numeric_checks_still_run():
    f = _run("Short-circuit rating: not less than 65 kA", "short-circuit rating", ">=", "65 kA", "complies",
             "50 kA", "Short circuit rating: 50 kA")
    assert f.status == ComplianceStatus.NEEDS_REVIEW and "Numeric check" in f.explanation


# ------------------------------------------------------------------------------------- spec coverage PART roles

def test_coverage_reads_the_part_title():
    spec = Document(doc_id="s", title="s", path="s.md", pages=[
        "PART 3 -  PRODUCTS\n3.02 TRANSFORMERS\nA. Basic Impulse Level:  10 kV.\n"
        "PART 4 -  EXECUTION\n4.01 INSTALLATION\nA. Install level and plumb.\n"])
    kinds = {p.label: p.kind for p in split_paragraphs(spec)}
    assert kinds["3.02.A"] == "normative" and kinds["4.01.A"] == "execution"
    plain = Document(doc_id="s", title="s", path="s.md", pages=[
        "PART 2\n2.1 RATINGS\nA. 65 kA.\nPART 3\n3.1 INSTALLATION\nA. Install level.\n"])
    kinds = {p.label: p.kind for p in split_paragraphs(plain)}
    assert kinds["2.1.A"] == "normative" and kinds["3.1.A"] == "execution"   # no titles: CSI numbering

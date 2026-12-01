"""Bid leveling with a fake LLM. Expected totals worked out by hand:

A Northbridge  base 1,184,500, all scope priced                        -> 1,184,500 eligible
B Calder       base   962,000 + freight 28,750 (median A 39,000/C 18,500)
               + startup 25,000 (median 26,000/24,000) + training 5,750 (median 5,500/6,000)
               + spares 15,500 (A) + seismic 5,000 (allowance) + copper bus alt 58,400
                                                                       -> 1,100,400 ineligible (50 kA uncured)
C Westmark     stated 1,048,500 but lines sum 1,058,500 (+10,000) + spares 15,500 (A)
                                                                       -> 1,074,000 conditional (ERMS adder unpriced)
"""

import pytest

from procura import api
from tests.conftest import FakeLLM


def c(page, quote):
    return {"page": page, "quote": quote}


def m(page, quote, amount):
    return {"page": page, "quote": quote, "amount_text": amount}


def scope(sid, status, page=None, quote=None, note="."):
    return {"scope_id": sid, "status": status, "page": page, "quote": quote, "note": note}


def term(page, quote, text):
    return {"page": page, "quote": quote, "text": text}


NONE_TERM = {"page": None, "quote": None, "text": None}

READ_A = {
    "vendor_name": "Northbridge Electric Mfg.",
    "base_total": m(1, "Total lump sum: $1,184,500", "$1,184,500"),
    "line_items": [
        {**m(1, "Switchboard MSB-1, 4000 A, 480Y/277 V, 100 kA, six sections | $1,098,500", "$1,098,500"),
         "description": "Switchboard", "scope_ids": ["S1"]},
        {**m(1, "Startup and field service, 5 days | $26,000", "$26,000"), "description": "Startup", "scope_ids": ["S3"]},
        {**m(1, "Owner training, 1 day on site | $5,500", "$5,500"), "description": "Training", "scope_ids": ["S4"]},
        {**m(1, "Spare breakers: two 1200 A feeder breakers | $15,500", "$15,500"), "description": "Spares", "scope_ids": ["S5"]},
        {**m(1, "Freight, FOB jobsite, offloading by others | $39,000", "$39,000"), "description": "Freight", "scope_ids": ["S2"]},
    ],
    "scope": [
        scope("S1", "included", 1, "Switchboard MSB-1, 4000 A, 480Y/277 V, 100 kA, six sections"),
        scope("S2", "clarified", 1, "Freight, FOB jobsite, offloading by others", "offloading excluded"),
        scope("S3", "included", 1, "Startup and field service, 5 days"),
        scope("S4", "included", 1, "Owner training, 1 day on site"),
        scope("S5", "included", 1, "Spare breakers: two 1200 A feeder breakers"),
        scope("S6", "included", 2, "Seismic certification documentation per ICC-ES AC156 included."),
        scope("S7", "included", 2, "Submittals, shop drawings and O&M manuals included."),
    ],
    "alternates": [],
    "exclusions": [{**c(2, "Exclusions: installation, field testing by NETA agency, offloading and rigging at jobsite."),
                    "text": "installation, NETA testing, offloading and rigging", "scope_id": None}],
    "lead_time": term(2, "Lead time: 38-42 weeks after receipt of approved submittals.", "38-42 weeks"),
    "validity_days": 60, "validity": term(2, "Validity: 60 days from proposal date.", "60 days"),
    "escalation_clause": NONE_TERM,
    "payment_terms": term(2, "Payment: net 30 days, 10% on approved submittals, 90% on delivery.", "net 30"),
    "warranty": term(2, "Warranty: 24 months from substantial completion.", "24 months"),
}

READ_B = {
    "vendor_name": "Calder Power Systems",
    "base_total": m(1, "Quotation total: $962,000", "$962,000"),
    "line_items": [
        {**m(1, "Distribution switchboard, 4000 A main, 480Y/277 V, CPS-DS line | $905,000", "$905,000"),
         "description": "Switchboard", "scope_ids": ["S1"]},
        {**m(1, "Surge protective device | $22,000", "$22,000"), "description": "SPD", "scope_ids": ["S1"]},
        {**m(1, "Power meter | $35,000", "$35,000"), "description": "Meter", "scope_ids": ["S1"]},
    ],
    "scope": [
        scope("S1", "included", 1, "Distribution switchboard, 4000 A main, 480Y/277 V, CPS-DS line"),
        scope("S2", "excluded", 2, "Freight to jobsite not included."),
        scope("S3", "by_others", 2, "Startup, commissioning and training by others."),
        scope("S4", "by_others", 2, "Startup, commissioning and training by others."),
        scope("S5", "not_addressed"),
        # model error: claims seismic is included with an invented quote
        scope("S6", "included", 2, "Seismic certification per AC156 included."),
        scope("S7", "clarified", 2, "Standard documentation (product data and outline drawings) included.", "no O&M manuals"),
    ],
    "alternates": [
        {**m(1, "Copper bus in lieu of aluminum: add $58,400", "$58,400"), "description": "Copper bus",
         "cures_req_ids": ["R-2.3.A-1"]},
    ],
    "exclusions": [],
    "lead_time": term(2, "Lead time: 30-34 weeks after release.", "30-34 weeks"),
    "validity_days": 30, "validity": term(2, "Quotation valid for 30 days.", "30 days"),
    "escalation_clause": term(2, "Prices subject to adjustment for copper and aluminum per the metals price index",
                              "metals price index adjustment"),
    "payment_terms": term(2, "Payment: 30% with order, balance net 30.", "30% with order"),
    "warranty": term(2, "Warranty: 12 months from shipment.", "12 months"),
}

READ_C = {
    "vendor_name": "Westmark Switchgear Co.",
    "base_total": m(1, "BASE BID TOTAL: $1,048,500", "$1,048,500"),
    "line_items": [
        {**m(1, "Switchboard equipment, 4000 A, 65 kA fully rated: $1,010,000", "$1,010,000"),
         "description": "Switchboard", "scope_ids": ["S1"]},
        {**m(1, "Freight to jobsite (FOB jobsite): $18,500", "$18,500"), "description": "Freight", "scope_ids": ["S2"]},
        {**m(1, "Startup and field service (4 days): $24,000", "$24,000"), "description": "Startup", "scope_ids": ["S3"]},
        {**m(1, "Owner training (1 day): $6,000", "$6,000"), "description": "Training", "scope_ids": ["S4"]},
    ],
    "scope": [
        scope("S1", "included", 1, "Switchboard equipment, 4000 A, 65 kA fully rated"),
        scope("S2", "included", 1, "Freight to jobsite (FOB jobsite)"),
        scope("S3", "included", 1, "Startup and field service (4 days)"),
        scope("S4", "included", 1, "Owner training (1 day)"),
        scope("S5", "excluded", 2, "Spare parts are not included and can be quoted on request."),
        scope("S6", "included", 2, "Included: seismic certification per AC156"),
        scope("S7", "included", 2, "submittals and O&M manuals"),
    ],
    "alternates": [
        {**m(2, "Arc energy reduction maintenance switches are not included in this bid; available as an adder.", None),
         "description": "Arc energy reduction switches", "cures_req_ids": ["R-2.5.B-1"]},
    ],
    "exclusions": [],
    "lead_time": term(2, "Lead time: 44-48 weeks from approved drawings.", "44-48 weeks"),
    "validity_days": 45, "validity": term(2, "Price valid 45 days.", "45 days"),
    "escalation_clause": NONE_TERM,
    "payment_terms": term(2, "Payment terms: net 45.", "net 45"),
    "warranty": NONE_TERM,
}


def finding(req_id, attribute, status, text, value):
    return {"requirement": {"req_id": req_id, "attribute": attribute, "text": text}, "status": status,
            "submitted_value": value}


COMPLIANCE = {
    "vendor_a_northbridge": {"result": {"recommendation": "approve", "critical_deviations": [], "findings": []}},
    "vendor_b_calder": {"result": {
        "recommendation": "revise_and_resubmit",
        "critical_deviations": ["R-2.2.C-1", "R-2.3.A-1"],
        "findings": [
            finding("R-2.2.C-1", "short-circuit current rating", "deviates", "not less than 65 kA", "50 kA"),
            finding("R-2.3.A-1", "bus material", "deviates", "Aluminum bus is not acceptable.", "aluminum"),
        ]}},
    "vendor_c_westmark": {"result": {
        "recommendation": "revise_and_resubmit",
        "critical_deviations": ["R-2.5.B-1"],
        "findings": [
            finding("R-2.5.B-1", "arc energy reduction switch", "missing", "provide an arc energy reduction maintenance switch", None),
            finding("R-2.6.A-1", "meter accuracy", "deviates", "ANSI C12.20 Class 0.2", "Class 0.5"),
        ]}},
}


def _run(data_dir, compliance=COMPLIANCE, reads=None):
    reads = reads or {"read_bid_vendor_a": READ_A, "read_bid_vendor_b": READ_B, "read_bid_vendor_c": READ_C}
    bids_dir = data_dir / "bids"
    bids = [{"vendor_id": v, "bid_path": str(bids_dir / f"bid_{v}.md")}
            for v in ("vendor_a_northbridge", "vendor_b_calder", "vendor_c_westmark")]
    return api.run_level_bids(bids, str(bids_dir / "scope_checklist.json"), compliance, llm=FakeLLM(reads))


def test_leveled_totals_and_award(data_dir):
    out = _run(data_dir)
    rep = out["result"]
    v = {x["vendor_id"]: x for x in rep["vendors"]}

    assert v["vendor_a_northbridge"]["adjusted_total_usd"] == pytest.approx(1_184_500)
    assert v["vendor_b_calder"]["adjusted_total_usd"] == pytest.approx(1_100_400)
    assert v["vendor_c_westmark"]["adjusted_total_usd"] == pytest.approx(1_074_000)

    assert v["vendor_a_northbridge"]["award_eligibility"] == "eligible"
    assert v["vendor_b_calder"]["award_eligibility"] == "ineligible"
    assert v["vendor_c_westmark"]["award_eligibility"] == "conditional"

    assert rep["recommended_vendor_id"] == "vendor_c_westmark"
    assert rep["runner_up_vendor_id"] == "vendor_a_northbridge"
    assert rep["spread_usd"] == pytest.approx(110_500)
    assert any("lowest" in r and "Calder" in r for r in rep["award_reasons"])  # cheapest base bid, excluded
    assert out["needs_human"] is True


def test_calder_gaps_risks_and_invented_inclusion(data_dir):
    b = {x["vendor_id"]: x for x in _run(data_dir)["result"]["vendors"]}["vendor_b_calder"]
    lines = {ln["scope_id"]: ln for ln in b["lines"]}

    assert lines["S2"]["plug_method"] == "other_bidders" and lines["S2"]["adjustment_usd"] == 28_750
    assert "Northbridge" in lines["S2"]["plug_basis"] and "Westmark" in lines["S2"]["plug_basis"]
    assert lines["S5"]["plug_method"] == "other_bidders" and lines["S5"]["adjustment_usd"] == 15_500
    # invented "seismic included" quote is rejected -> treated as a gap, priced at the allowance
    assert lines["S6"]["status"] == "not_addressed" and lines["S6"]["plug_method"] == "allowance"
    assert any(a["kind"] == "compliance_cure" and a["amount_usd"] == 58_400 for a in b["adjustments"])

    kinds = {r["kind"] for r in b["risks"]}
    assert {"escalation", "short_validity", "payment_terms", "non_compliance"} <= kinds
    assert b["lead_time_weeks"] == [30, 34]


def test_westmark_arithmetic_error_caught(data_dir):
    out = _run(data_dir)
    c_ = {x["vendor_id"]: x for x in out["result"]["vendors"]}["vendor_c_westmark"]
    assert c_["base_bid_usd"] == 1_048_500 and c_["line_items_sum_usd"] == 1_058_500
    assert any(r["kind"] == "arithmetic_error" and r["severity"] == "high" for r in c_["risks"])
    assert any("arithmetic" in r for r in out["human_review_reasons"])
    assert any("R-2.5.B-1" in g for g in c_["unpriced_gaps"])


def test_hidden_exclusion_found(data_dir):
    a = {x["vendor_id"]: x for x in _run(data_dir)["result"]["vendors"]}["vendor_a_northbridge"]
    assert any(r["kind"] == "hidden_exclusion" for r in a["risks"])


def test_misread_amount_is_not_trusted(data_dir):
    bad_a = {**READ_A, "line_items": [dict(li) for li in READ_A["line_items"]]}
    bad_a["line_items"][1]["amount_text"] = "$26,500"  # quote says $26,000
    out = _run(data_dir, reads={"read_bid_vendor_a": bad_a, "read_bid_vendor_b": READ_B,
                                "read_bid_vendor_c": READ_C})
    assert any("$26,500" in r and "not verified" in r for r in out["human_review_reasons"])


def test_without_compliance_the_award_is_wrong_and_flagged(data_dir):
    """Why the specialists must chain: leveling scope alone still picks Calder (gaps priced: $962,000 ->
    $1,042,000), a bid that is technically unacceptable. The output warns that compliance was not checked."""
    out = _run(data_dir, compliance=None)
    rep = out["result"]
    calder = {x["vendor_id"]: x for x in rep["vendors"]}["vendor_b_calder"]
    assert calder["adjusted_total_usd"] == pytest.approx(1_042_000)
    assert rep["recommended_vendor_id"] == "vendor_b_calder"
    assert calder["eligibility_reason"] == "compliance not checked"
    assert any(r.startswith("WARNING: technical compliance was not checked") for r in rep["award_reasons"])
    assert any(r["kind"] == "non_compliance" for r in calder["risks"])


def test_mcp_registers_level_bids():
    import asyncio

    from procura.server import server

    assert "level_bids" in {t.name for t in asyncio.run(server.list_tools())}

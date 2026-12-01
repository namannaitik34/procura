from datetime import date

import pytest

from procura import api
from procura.specialists.lead_time import LeadItem, categorize, clock_basis, forecast
from procura.tables import load_table, norm_tag

AS_OF = "2026-11-26"


@pytest.fixture
def paths(data_dir):
    root = data_dir.parent
    return {
        "schedule": str(data_dir / "schedule.csv"),
        "log": str(data_dir / "procurement_log.csv"),
        "history": root / "reference" / "lead_time_history.csv",
        "cycles": root / "reference" / "submittal_cycles.csv",
    }


@pytest.mark.parametrize("text,basis", [
    ("44-48 weeks from approved drawings", "approval"),
    ("60-70 weeks after approved submittals", "approval"),
    ("Lead time: 30-34 weeks after release.", "approval"),
    ("52-56 weeks after receipt of order", "order"),
    ("36 weeks ARO", "order"),
    ("about 40 weeks", "unknown"),
])
def test_clock_basis(text, basis):
    assert clock_basis(text) == basis


def test_categorize_and_tag_linking():
    assert categorize("Main switchboard 4000 A") == "switchboard"
    assert categorize("UPS system 1500 kVA") == "ups"
    assert categorize("Power distribution unit 300 kVA") is None
    assert norm_tag("ATS 1") == norm_tag("ats-1") == "ATS1"


def _item(paths, tag):
    row = next(r for r in load_table(paths["log"]) if r.get("tag") == tag)
    return LeadItem.from_row(row)


def test_forecast_is_reproducible_and_cited(paths):
    hist, cyc = load_table(paths["history"]), load_table(paths["cycles"])
    a = forecast(_item(paths, "GEN-1"), hist, cyc, date.fromisoformat(AS_OF)).result
    b = forecast(_item(paths, "GEN-1"), hist, cyc, date.fromisoformat(AS_OF)).result
    assert a == b  # same inputs, same answer
    assert a.arrival_p10 < a.arrival_p50 < a.arrival_p90  # a range, not a point
    assert a.clock_basis == "order" and a.history_n == 8
    assert any(s.doc_id == "lead_time_history" and s.row for s in a.sources)
    assert any("slipped" in d for d in a.drivers)


def test_revise_resubmit_is_later_than_approving_now(paths):
    hist, cyc = load_table(paths["history"]), load_table(paths["cycles"])
    as_of = date.fromisoformat(AS_OF)
    item = _item(paths, "XFMR-1")
    base = forecast(item, hist, cyc, as_of).result
    now = forecast(item, hist, cyc, as_of, approve_now=True).result
    assert base.arrival_p50 > now.arrival_p50
    assert any("has NOT started" in d for d in base.drivers)


def test_unknown_category_is_low_confidence(paths):
    out = api.run_lead_time(paths["log"], "PDU-3", AS_OF)
    assert out["needs_human"] and out["confidence"] < 0.6
    assert any("pooled" in d for d in out["result"]["drivers"])


def test_unknown_tag():
    out = api.run_lead_time("data/project_alpha/procurement_log.csv", "NOPE-9", AS_OF)
    assert out["needs_human"] and "not found" in out["result"]["error"]


def test_delivery_risk_ranking(paths):
    out = api.run_delivery_risk(paths["schedule"], paths["log"], AS_OF)
    items = {i["tag"]: i for i in out["result"]["items"]}
    ranked = [i["tag"] for i in out["result"]["items"]]

    assert ranked[0] == "XFMR-1" and items["XFMR-1"]["severity"] == "high"
    assert any("Escalate" in a["action"] for a in items["XFMR-1"]["actions"])
    assert items["MSB-1"]["severity"] == "high"
    fast = next(a for a in items["MSB-1"]["actions"] if "fast-track the submittal" in a["action"])
    assert fast["p_late_after"] < items["MSB-1"]["p_late"] - 0.5  # the action measurably helps
    assert fast["needs_approval"]  # it releases a PO: money, so a person signs off
    xfmr_fix = next(a for a in items["XFMR-1"]["actions"] if "resubmittal" in a["action"])
    assert not xfmr_fix["needs_approval"]  # pushing an open review commits nothing
    assert items["UPS-1"]["severity"] == "low"
    # records in only one system are flagged, never silently dropped
    assert items["ATS 1"]["severity"] == "unlinked" and items["PDU-3"]["severity"] == "unlinked"
    assert len(out["result"]["unlinked_records"]) == 2
    assert out["needs_human"]


def test_risk_uses_bid_leveling_and_tests_other_bidders(paths, data_dir):
    from tests.test_bid_leveling import _run

    leveling = _run(data_dir)  # recommends Westmark (44-48 wks), runner-up Northbridge (38-42 wks, +$110,500)
    out = api.run_delivery_risk(paths["schedule"], paths["log"], AS_OF, leveling=leveling, leveling_tag="MSB 1")
    msb = next(i for i in out["result"]["items"] if i["tag"] == "MSB-1")
    assert msb["forecast"]["vendor"] == "Westmark Switchgear Co."
    assert msb["forecast"]["quoted_weeks"] == [44, 48]
    alt = next(a for a in msb["actions"] if "Northbridge" in a["action"])
    assert alt["cost_usd"] == pytest.approx(110_500)
    assert alt["p_late_after"] < msb["p_late"]
    # Calder is ineligible, so it is never offered as a schedule fix
    assert not any("Calder" in a["action"] for a in msb["actions"])


def test_mcp_registers_forecast_tools():
    import asyncio

    from procura.server import server

    names = {t.name for t in asyncio.run(server.list_tools())}
    assert {"predict_lead_time", "assess_delivery_risk"} <= names

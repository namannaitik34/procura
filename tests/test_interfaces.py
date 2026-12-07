"""Interface checks between packages: hand-calculated cases, no model calls except the grounding test."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from procura import api
from procura.ingest import load_document
from procura.schemas import Rating, Source
from procura.specialists import interfaces as itf

from .conftest import FakeLLM

# 2000 kVA, 480 V, 5.75 %Z: FLA = 2,000,000 / (sqrt3 x 480) = 2405.6 A
FLA = 2_000_000 / (math.sqrt(3) * 480)
ISC_NOMINAL = FLA / 0.0575            # 41,837 A
ISC_WORST = FLA / (0.0575 * 0.925)    # 45,229 A (IEEE +/-7.5 % tolerance)


def R(pkg: str, name: str, value: str) -> Rating:
    return Rating(package=pkg, name=name, value=value,
                  source=Source(doc_id=pkg.lower(), page=1, quote=value, verified=True))


def xfmr(z: str = "5.75 %") -> list[Rating]:
    return [R("XFMR-1", "kva", "2000 kVA"), R("XFMR-1", "secondary_voltage", "480Y/277 V"),
            R("XFMR-1", "primary_voltage", "13.8 kV"), R("XFMR-1", "impedance", z)]


def board(sccr: str = "65 kA", main: str = "3000 A", bus: str = "4000 A", gfp: bool = True) -> list[Rating]:
    out = [R("SWBD-1", "voltage", "480Y/277 V"), R("SWBD-1", "sccr", sccr), R("SWBD-1", "main_device", main),
           R("SWBD-1", "bus_ampacity", bus)]
    if gfp:
        out.append(R("SWBD-1", "ground_fault_protection", "Ground fault protection on main"))
    return out


PKGS = [{"tag": "XFMR-1", "kind": "transformer"}, {"tag": "SWBD-1", "kind": "switchboard"}]
LINK = [["XFMR-1", "SWBD-1"]]


def run(ratings, packages=PKGS, links=LINK, **kw):
    env = itf.check_interfaces(packages, {}, links, FakeLLM({}), ratings=ratings, **kw)
    return env, {(c["check"], tuple(c["between"])): c for c in env.result.get("checks", [])}


def test_hand_calculated_fault_current():
    env, checks = run(xfmr() + board())
    assert env.result["available_fault_a"]["SWBD-1"] == round(ISC_WORST)
    c = checks[("fault_duty", ("SWBD-1",))]
    assert c["status"] == "pass"
    assert "2,406 A" in c["detail"] and "41.8 kA" in c["detail"] and "45.2 kA" in c["detail"]
    assert any("infinite utility" in a for a in c["assumptions"])
    assert env.result["decision"] == "coordinated" and not env.needs_human


@pytest.mark.parametrize("sccr,status", [("65 kA", "pass"), ("50 kA", "pass"), ("42 kA", "investigate"),
                                         ("35 kA", "fail")])
def test_fault_duty_bands(sccr, status):
    # 42 kA sits between 41.8 kA (nominal Z) and 45.2 kA (lowest Z in tolerance): needs a study, not a verdict
    _, checks = run(xfmr() + board(sccr=sccr))
    assert checks[("fault_duty", ("SWBD-1",))]["status"] == status


def test_stated_tolerance_and_utility_lower_the_fault():
    rs = xfmr() + board(sccr="42 kA") + [R("XFMR-1", "impedance_tolerance", "+/- 2.5 %")]
    # stated +/-2.5 %: lowest Z 5.606 % -> 42,910 A, still above 42 kA
    _, checks = run(rs)
    assert checks[("fault_duty", ("SWBD-1",))]["status"] == "investigate"
    # utility 500 MVA adds 2000 / 500,000 = 0.004 pu: 2405.6 / (0.056063 + 0.004) = 40,052 A, under 42 kA
    env, checks = run(rs, utility_fault_mva=500)
    c = checks[("fault_duty", ("SWBD-1",))]
    assert c["status"] == "pass" and env.result["available_fault_a"]["SWBD-1"] == 40052
    assert any("500 MVA" in a for a in c["assumptions"])


def test_secondary_protection_next_standard_size():
    # 125 % x 2405.6 = 3007 A -> next standard size 4000 A (NEC 240.6(A))
    _, checks = run(xfmr() + board(main="4000 A"))
    assert checks[("secondary_protection", ("XFMR-1", "SWBD-1"))]["status"] == "pass"
    _, checks = run(xfmr() + board(main="5000 A", bus="5000 A"))
    c = checks[("secondary_protection", ("XFMR-1", "SWBD-1"))]
    assert c["status"] == "fail" and "4,000 A" in c["detail"]


def test_undersized_main_and_bus():
    _, checks = run(xfmr() + board(main="2000 A", bus="1600 A"))
    assert checks[("capacity", ("XFMR-1", "SWBD-1"))]["status"] == "investigate"
    assert checks[("bus_vs_main", ("SWBD-1",))]["status"] == "fail"


def test_ground_fault_rule():
    _, checks = run(xfmr() + board(gfp=False))
    assert checks[("ground_fault_protection", ("SWBD-1",))]["status"] == "investigate"
    _, checks = run(xfmr() + board(main="800 A", gfp=False))
    assert ("ground_fault_protection", ("SWBD-1",)) not in checks   # under 1000 A: rule does not apply


def test_generator_ats_ups_chain():
    # 1500 kW / 0.8 pf = 1875 kVA -> 2255 A at 480 V; X"d 0.12 -> 18.8 kA
    pk = PKGS + [{"tag": "GEN-1", "kind": "generator"}, {"tag": "ATS-1", "kind": "ats"},
                 {"tag": "UPS-1", "kind": "ups"}]
    links = LINK + [["SWBD-1", "ATS-1"], ["GEN-1", "ATS-1"], ["ATS-1", "UPS-1"]]
    rs = xfmr() + board() + [
        R("GEN-1", "kw", "1500 kW"), R("GEN-1", "voltage", "480 V"), R("GEN-1", "subtransient_reactance", "0.12"),
        R("ATS-1", "voltage", "480 V"), R("ATS-1", "rated_current", "2000 A"), R("ATS-1", "sccr", "42 kA"),
        R("UPS-1", "input_voltage", "208 V"), R("UPS-1", "sccr", "65 kA")]
    env, checks = run(rs, pk, links)
    cap = checks[("capacity", ("GEN-1", "ATS-1"))]
    assert cap["status"] == "fail" and "2,255 A" in cap["detail"]
    assert any("power factor 0.8" in a for a in cap["assumptions"])
    # the ATS sees the higher of the two sources: the utility side (45.2 kA), not the generator (18.8 kA)
    assert env.result["available_fault_a"]["ATS-1"] == round(ISC_WORST)
    assert checks[("fault_duty", ("ATS-1",))]["status"] == "investigate"
    assert checks[("voltage_match", ("ATS-1", "UPS-1"))]["status"] == "fail"
    assert env.result["decision"] == "conflict"


def test_conflicting_values_never_pass():
    rs = xfmr() + board() + [R("SWBD-1", "sccr", "35 kA")]
    _, checks = run(rs)
    assert checks[("fault_duty", ("SWBD-1",))]["status"] == "fail"   # the lower figure is used
    rs = xfmr() + board() + [R("SWBD-1", "sccr", "100 kA")]
    _, checks = run(rs)
    c = checks[("fault_duty", ("SWBD-1",))]
    assert c["status"] == "investigate" and "several values" in c["detail"]


def test_missing_rating_is_indeterminate_not_pass():
    env, checks = run([r for r in xfmr() if r.name != "impedance"] + board())
    c = checks[("fault_duty", ("SWBD-1",))]
    assert c["status"] == "indeterminate" and "impedance" in c["detail"]
    assert env.result["decision"] == "incomplete" and env.needs_human


def test_bad_input_is_reported():
    env, _ = run([], packages=[{"tag": "A", "kind": "toaster"}], links=[["A", "B"]])
    assert "error" in env.result and env.needs_human


def test_reading_is_grounded(tmp_path):
    (tmp_path / "xf.md").write_text(
        "=== PAGE 1 ===\nDry-type transformer 2000 kVA, 13.8 kV delta primary, 480Y/277 V secondary.\n"
        "Impedance: 5.75 % nominal.\n", encoding="utf-8")
    (tmp_path / "sb.md").write_text(
        "=== PAGE 1 ===\nSwitchboard rated 480Y/277 V, 3 phase 4 wire.\nShort circuit rating 65,000 A RMS symmetrical."
        "\nMain breaker 3000 A, main bus 4000 A. Ground fault protection on the main.\n", encoding="utf-8")
    fake = FakeLLM({
        "interfaces_XFMR-1": {"ratings": [
            {"name": "kva", "value": "2000 kVA", "doc_id": "xf", "page": 1, "quote": "transformer 2000 kVA"},
            {"name": "secondary_voltage", "value": "480Y/277 V", "doc_id": "xf", "page": 1,
             "quote": "480Y/277 V secondary"},
            {"name": "impedance", "value": "5.75 %", "doc_id": "xf", "page": 1, "quote": "Impedance: 5.75 % nominal"},
            {"name": "impedance_tolerance", "value": "1 %", "doc_id": "xf", "page": 1,
             "quote": "tolerance 1 % on impedance"},                      # not in the document: dropped
        ]},
        "interfaces_SWBD-1": {"ratings": [
            {"name": "voltage", "value": "480Y/277 V", "doc_id": "sb", "page": 1, "quote": "Switchboard rated 480Y/277 V"},
            {"name": "sccr", "value": "100 kA", "doc_id": "sb", "page": 1,
             "quote": "Short circuit rating 65,000 A RMS symmetrical"},  # value not in the quote: dropped
            {"name": "main_device", "value": "3000 A", "doc_id": "sb", "page": 1, "quote": "Main breaker 3000 A"},
            {"name": "ground_fault_protection", "value": "yes", "doc_id": "sb", "page": 1,
             "quote": "Ground fault protection on the main"},
        ]},
    })
    pk = [{"tag": "XFMR-1", "kind": "transformer", "docs": [str(tmp_path / "xf.md")]},
          {"tag": "SWBD-1", "kind": "switchboard", "docs": [str(tmp_path / "sb.md")]}]
    out = api.run_interface_check(pk, LINK, llm=fake)
    used = {(r["package"], r["name"]): r["used"] for r in out["result"]["ratings"]}
    assert used[("XFMR-1", "impedance_tolerance")] is False
    assert used[("SWBD-1", "sccr")] is False and used[("SWBD-1", "main_device")] is True
    checks = {c["check"]: c for c in out["result"]["checks"]}
    assert checks["fault_duty"]["status"] == "indeterminate"     # the only SCCR quote failed: nothing is guessed
    assert checks["secondary_protection"]["status"] == "pass"
    assert out["needs_human"] and out["run_id"]
    # re-check from the saved ratings with a corrected rating: no model call
    fixed = [r for r in out["result"]["ratings"] if r["used"]] + [R("SWBD-1", "sccr", "65,000 A").model_dump()]
    again = api.run_interface_check(pk, LINK, ratings=fixed, llm=FakeLLM({}))
    assert {c["check"]: c["status"] for c in again["result"]["checks"]}["fault_duty"] == "pass"
    assert again["meta"]["llm_calls"] == 0
    assert load_document(tmp_path / "xf.md").page_count == 1


def test_shipped_example_runs_offline():
    root = Path(__file__).resolve().parents[1]
    proj = json.loads((root / "data/interfaces_example/project.json").read_text(encoding="utf-8"))
    ratings = json.loads((root / "data/interfaces_example/ratings.json").read_text(encoding="utf-8"))
    out = api.run_interface_check(proj["packages"], proj["links"], ratings=ratings["result"]["ratings"],
                                  llm=FakeLLM({}))
    r = out["result"]
    bad = [(c["check"], c["between"]) for c in r["checks"] if c["status"] != "pass"]
    assert bad == [("capacity", ["G-1", "ATS-1"])] and r["decision"] == "conflict"
    assert r["available_fault_a"]["ATS-1"] == r["available_fault_a"]["MSB-1"] == 56536   # utility side governs

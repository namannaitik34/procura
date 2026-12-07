"""Confidence calibration, from the committed paragraph records (no model calls, no runs/ folder needed)."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))
import calibration as cal  # noqa: E402

from procura.specialists.compliance import CONF, HUMAN_THRESHOLD  # noqa: E402

NEW_BLIND = {"real_xfmr_compliance", "real_ups_compliance"}  # run after the table was set: a fresh held-out test


def _rows():
    return [json.loads(x) for x in cal.DATA.read_text(encoding="utf-8").splitlines() if x.strip()]


def _cloud(role):
    return [r for r in _rows() if r["role"] == role and not r["model"].startswith("local")]


def test_todays_table_was_calibrated_on_the_held_out_runs_it_was_judged_on():
    ho = [r for r in _cloud("held_out") if r["set"] not in NEW_BLIND]
    assert len(ho) >= 100
    before, after = cal.summary(ho)["ece"], cal.summary(cal.rescore(ho))["ece"]
    assert before > 0.15 and after < 0.08          # fitted on dev only; judged here


def test_later_blind_sets_are_worse_and_reported_as_such():
    # recorded, not hidden: on the transformer and UPS sets the 96% answers were right 11 of 18 times
    new = [r for r in _cloud("held_out") if r["set"] in NEW_BLIND]
    top = [r for r in cal.rescore(new) if r["status"] != "needs_review" and r["confidence"] >= 0.935]
    assert len(top) == 18 and sum(r["correct"] for r in top) == 11
    assert 0.08 < cal.summary(cal.rescore(_cloud("held_out")))["ece"] < 0.09   # the 8.7 points in the README


def test_calibration_did_not_change_who_goes_to_a_person():
    # every level stays on the side of the hand-off line it was on before calibration
    before = {"exact": 0.95, "normalized": 0.92, "textual": 0.80, "inferred": 0.35, "none": 0.70}
    for level, value in CONF.items():
        assert (value < HUMAN_THRESHOLD) == (before[level.value] < HUMAN_THRESHOLD)


def test_errors_are_mostly_handed_to_a_person():
    dev = cal.summary(_cloud("dev"))
    assert dev["wrong_handed_off"] / dev["wrong"] > 0.9 and dev["auto_accuracy"] > 0.98
    ho = cal.summary(_cloud("held_out"))   # weaker on held-out runs: 15 of 23, and 94.5% right when not handed off
    assert ho["wrong_handed_off"] / ho["wrong"] > 0.6 and ho["auto_accuracy"] > 0.94


def test_report_runs(tmp_path):
    assert cal.main(["--out", str(tmp_path / "c.txt")]) == 0
    assert "today's confidence table" in (tmp_path / "c.txt").read_text(encoding="utf-8")

"""Confidence calibration, from the committed paragraph records (no model calls, no runs/ folder needed)."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))
import calibration as cal  # noqa: E402

from procura.specialists.compliance import CONF, HUMAN_THRESHOLD  # noqa: E402


def _rows():
    return [json.loads(x) for x in cal.DATA.read_text(encoding="utf-8").splitlines() if x.strip()]


def _cloud(role):
    return [r for r in _rows() if r["role"] == role and not r["model"].startswith("local")]


def test_todays_table_is_calibrated_on_held_out_runs():
    ho = _cloud("held_out")
    assert len(ho) >= 100
    before, after = cal.summary(ho)["ece"], cal.summary(cal.rescore(ho))["ece"]
    assert before > 0.15 and after < 0.08          # fitted on dev only; judged here


def test_calibration_did_not_change_who_goes_to_a_person():
    # every level stays on the side of the hand-off line it was on before calibration
    before = {"exact": 0.95, "normalized": 0.92, "textual": 0.80, "inferred": 0.35, "none": 0.70}
    for level, value in CONF.items():
        assert (value < HUMAN_THRESHOLD) == (before[level.value] < HUMAN_THRESHOLD)


def test_errors_are_mostly_handed_to_a_person():
    sm = cal.summary(_cloud("dev") + _cloud("held_out"))
    assert sm["wrong_handed_off"] / sm["wrong"] > 0.9
    assert sm["auto_accuracy"] > 0.98


def test_report_runs(tmp_path):
    assert cal.main(["--out", str(tmp_path / "c.txt")]) == 0
    assert "today's confidence table" in (tmp_path / "c.txt").read_text(encoding="utf-8")

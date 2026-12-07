"""The independent quote re-check (eval/recheck_quotes.py) agrees with grounding and catches tampering."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))
import recheck_quotes as rq  # noqa: E402


def test_recorded_demo_quotes_all_confirmed(capsys):
    for proj, snap in (("project_alpha", "snapshot"), ("project_beta", "snapshot_beta")):
        code = rq.main(["--docs", str(ROOT / "data" / proj), "--docs", str(ROOT / "data" / "reference"),
                        str(ROOT / "demo" / snap / "*.json")])
        assert code == 0, capsys.readouterr().out


def test_tampered_quotes_are_caught(tmp_path, capsys):
    (tmp_path / "doc.md").write_text("=== PAGE 1 ===\nRated 65 kA at 480 V.\n=== PAGE 2 ===\nCopper bus, "
                                     "tin-plated.\n", encoding="utf-8")
    env = {"sources": [
        {"doc_id": "doc", "page": 1, "quote": "Rated 65 kA at 480 V", "verified": True},       # fine
        {"doc_id": "doc", "page": 2, "quote": "Copper bus, tin-\nplated", "verified": True},   # fine (line break)
        {"doc_id": "doc", "page": 1, "quote": "Rated 100 kA at 480 V", "verified": True},      # altered value
        {"doc_id": "doc", "page": 1, "quote": "Copper bus, tin-plated", "verified": True},     # wrong page
        {"doc_id": "doc", "page": 1, "quote": "made up", "verified": False},                   # not claimed: skipped
    ]}
    (tmp_path / "env.json").write_text(json.dumps(env), encoding="utf-8")
    assert rq.main(["--docs", str(tmp_path), str(tmp_path / "env.json")]) == 1
    out = capsys.readouterr().out
    assert "confirmed 2, disagreements 2" in out and "found on page 2, not on the cited page 1" in out


def test_quote_across_page_break():
    pages = ["Body text.\nThe switchboard shall be rated for\nPage 1 of 9", "Spec header\ncontinuous duty at 40 C."]
    ok, why = rq.on_page(pages, 1, "The switchboard shall be rated for continuous duty at 40 C.")
    assert ok and "onto page 2" in why


def test_same_named_files_are_not_guessed(tmp_path, capsys):
    for d in ("a", "b"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "spec.md").write_text(f"text {d} here and more", encoding="utf-8")
    env = {"sources": [{"doc_id": "spec", "page": 1, "quote": "text a here", "verified": True}]}
    (tmp_path / "env.json").write_text(json.dumps(env), encoding="utf-8")
    assert rq.main(["--docs", str(tmp_path), str(tmp_path / "env.json")]) == 1   # nothing re-checked
    assert rq.main(["--doc", f"spec={tmp_path / 'a' / 'spec.md'}", str(tmp_path / "env.json")]) == 0

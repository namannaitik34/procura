"""Real-document evaluation plumbing: page ranges, paragraph matching and the gold/sources files.

The PDFs themselves are not in the repository (eval/fetch_real_docs.py downloads them), so nothing here needs them.
"""

import importlib.util
import json
from pathlib import Path

import pytest

from procura.ingest import load_document, split_page_range

ROOT = Path(__file__).resolve().parents[1]


def _doc(tmp_path):
    p = tmp_path / "cat.md"
    p.write_text("=== PAGE 1 ===\nfront cover\n=== PAGE 2 ===\nBus rated 65 kA\n=== PAGE 3 ===\nback page\n",
                 encoding="utf-8")
    return p


def test_split_page_range():
    assert split_page_range("a/b.pdf#pages=12-20") == (Path("a/b.pdf"), (12, 20))
    assert split_page_range("a/b.pdf#pages=5") == (Path("a/b.pdf"), (5, 5))
    assert split_page_range("a/b.pdf") == (Path("a/b.pdf"), None)
    with pytest.raises(ValueError):
        split_page_range("a.pdf#pages=9-3")


def test_page_range_keeps_real_page_numbers(tmp_path):
    d = load_document(f"{_doc(tmp_path)}#pages=2-2")
    assert d.page_count == 3 and d.page_text(2).strip() == "Bus rated 65 kA"
    assert d.page_text(1) == "" and d.page_text(3) == ""  # outside the range: never quotable
    r = d.render()
    assert '<page n="2">' in r and '<page n="1">' not in r and "front cover" not in r


def test_page_range_past_the_end(tmp_path):
    with pytest.raises(ValueError):
        load_document(f"{_doc(tmp_path)}#pages=2-9")


def _scorer():
    spec = importlib.util.spec_from_file_location("rce", ROOT / "eval" / "run_compliance_eval.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_prefix_matching_takes_worst_status():
    m = _scorer()
    keys = {"2.2.F.2", "2.2.F", "1.4.B"}
    assert m.scored_section("2.2.F.2.e", keys) == "2.2.F.2"
    assert m.scored_section("2.2.F.4", keys) == "2.2.F"
    assert m.scored_section("3.1.A", keys) == "3.1.A"
    assert m.scored_section("2.2.F.2.e", None) == "2.2.F.2.e"
    f = lambda sec, st: {"requirement": {"section": sec}, "status": st}  # noqa: E731
    got = m.section_status([f("2.2.F.2.a", "complies"), f("2.2.F.2.e", "deviates")], keys)
    assert got == {"2.2.F.2": "deviates"}


def test_real_gold_matches_sources():
    sources = json.loads((ROOT / "data" / "real" / "sources.json").read_text(encoding="utf-8"))
    files = {d["file"] for d in sources["documents"].values()}
    for name in ("real_swbd", "real_gen"):
        gold = json.loads((ROOT / "eval" / "gold" / f"{name}_compliance.json").read_text(encoding="utf-8"))
        assert gold["match"] == "prefix" and set(gold["sellers"]) == set(gold["vendors"])
        assert set(gold["sellers"]) == set(sources["sets"][name]["sellers"])
        for path in [gold["spec"]] + [d for s in gold["sellers"].values() for d in s["docs"]]:
            rel = str(split_page_range(path)[0]).replace("\\", "/").removeprefix("data/real/raw/")
            assert rel in files, path
        allowed = {"complies", "deviates", "missing", "needs_review"}
        for labels in gold["vendors"].values():
            for want in labels.values():
                assert set(want if isinstance(want, list) else [want]) <= allowed


def test_hyphen_at_line_break_matches_both_ways(tmp_path):
    """Real PDFs break 'cross-sectional' as 'cross-' + newline + 'sectional' (a real hyphen) and 'manufac-' + newline
    + 'turer' (a soft one). Both quotes must verify; a made-up quote still must not."""
    from procura.grounding import verify_quote

    p = tmp_path / "spec.md"
    p.write_text("=== PAGE 1 ===\nbus of sufficient cross-\nsectional area per the manufac-\nturer's data\n",
                 encoding="utf-8")
    d = load_document(p)
    assert verify_quote(d, "of sufficient cross-sectional area").found
    assert verify_quote(d, "per the manufacturer's data").found
    assert not verify_quote(d, "of sufficient cross-sectional volume").found


def test_extraction_prompt_keeps_every_list_item():
    from procura.specialists.compliance import EXTRACT_SYSTEM

    assert "give EVERY item its own requirement" in EXTRACT_SYSTEM


def test_quote_across_a_page_break_skips_running_headers(tmp_path):
    """A spec sentence that starts at the foot of page 2 and ends at the top of page 3, with the spec's running header
    in between, verifies and cites page 2. A sentence that is not in the document still fails."""
    from procura.grounding import verify_quote

    head = "Master Specifications\nSwitchboards 26 24 13 - {n}\n"
    pages = [head.format(n=1) + "Part 1 general.", head.format(n=2) + "B. The framework shall be fabricated on a die-formed",
             head.format(n=3) + "steel base for moving on rollers.", head.format(n=4) + "End of section."]
    p = tmp_path / "spec.md"
    p.write_text("".join(f"=== PAGE {i} ===\n{t}\n" for i, t in enumerate(pages, 1)), encoding="utf-8")
    d = load_document(p)
    r = verify_quote(d, "The framework shall be fabricated on a die-formed steel base for moving on rollers")
    assert r.found and r.page == 2 and "across pages 2-3" in r.reason
    assert not verify_quote(d, "The framework shall be fabricated on a die-formed aluminium base").found


def test_extraction_prompt_keeps_choice_lists_whole():
    from procura.specialists.compliance import EXTRACT_SYSTEM

    assert "Choices are not lists to split" in EXTRACT_SYSTEM and "operator 'in'" in EXTRACT_SYSTEM


def test_freeze_check_blocks_a_changed_checkout(tmp_path, monkeypatch):
    import json as _json
    import subprocess

    ev = _scorer()
    gold = tmp_path / "x_compliance.json"
    gold.write_text("{}", encoding="utf-8")
    assert ev.check_freeze(gold) is None                              # no freeze record: not a blind set
    try:
        real = subprocess.run(["git", "rev-parse", "HEAD:pyproject.toml"], cwd=ev.ROOT, capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return                                                         # not a git checkout (e.g. inside Docker)
    rec = {"commit": "0" * 40, "frozen_at": "2026-12-07", "paths": {"pyproject.toml": "0" * 40},
           "settings": {"PROCURA_MODEL": "claude-opus-5-5"}}
    (tmp_path / "x_compliance_freeze.json").write_text(_json.dumps(rec), encoding="utf-8")
    assert "differs from the frozen version" in ev.check_freeze(gold)
    rec["paths"]["pyproject.toml"] = real
    (tmp_path / "x_compliance_freeze.json").write_text(_json.dumps(rec), encoding="utf-8")
    monkeypatch.setenv("PROCURA_MODEL", "claude-sonnet-5-5")
    assert "PROCURA_MODEL" in ev.check_freeze(gold)
    monkeypatch.delenv("PROCURA_MODEL")
    if not subprocess.run(["git", "status", "--porcelain", "--", "pyproject.toml"], cwd=ev.ROOT,
                          capture_output=True, text=True).stdout.strip():
        assert ev.check_freeze(gold) is None


def test_budget_cap_stops_before_a_call_that_could_pass_it(monkeypatch):
    from procura import llm as L

    monkeypatch.setenv("PROCURA_MAX_COST_USD", "0.50")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-used")
    m = L.AnthropicLLM(model="claude-haiku-5-5", max_tokens=120_000)
    # $0.50 cap: 120,000 output tokens at $0.50/M is $0.06, so the full limit is allowed
    assert m._output_budget("s", "u" * 3000, "t") == 120_000
    m.usage.output_tokens = 999_000                       # $0.4995 already spent: under 4,000 tokens left
    with pytest.raises(L.BudgetExceeded):
        m._output_budget("s", "u" * 3000, "t")
    o = L.AnthropicLLM(model="claude-opus-5-5", max_tokens=64_000)
    # Opus at $20/M: $0.50 buys at most 25,000 output tokens, minus the input estimate
    assert 20_000 < o._output_budget("s", "u" * 3000, "t") < 25_000

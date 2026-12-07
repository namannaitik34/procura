"""Score the compliance specialist against hand-labelled gold answers.

    python eval/run_compliance_eval.py [--gold eval/gold/project_alpha_compliance.json]

A gold file names its spec, and either keeps each seller's submittal at <spec folder>/../submittals/<vendor>.md
(Alpha, Beta) or lists the seller documents under "sellers" (the real-document sets; a path may carry a page range,
"catalog.pdf#pages=12-20"). Fetch the real documents first: python eval/fetch_real_docs.py

Uses the real model: the cloud one (needs ANTHROPIC_API_KEY), or the local open-weight one with
PROCURA_BACKEND=local (run_private.ps1 -Eval). Requirements are extracted once
and reused for every vendor, exactly as Amber would do it.

Metrics
  * status accuracy        - per spec paragraph, finding status matches gold
  * problem recall         - of gold deviations/missing items, how many we flagged (deviates/missing/needs_review)
  * problem precision      - of items we flagged as deviates/missing, how many gold agrees are problems
  * false-approval rate    - gold problem marked 'complies' (the costly error)
  * unverified evidence    - evidence quotes that failed verification (hallucination attempts caught)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from procura import api  # noqa: E402
from procura.llm import BudgetExceeded, default_llm  # noqa: E402

sys.path.insert(0, str(ROOT / "eval"))
import recheck_quotes as recheck  # noqa: E402

SEVERITY = ["deviates", "missing", "needs_review", "complies"]
PROBLEM = {"deviates", "missing"}


def scored_section(sec: str, keys: set[str] | None) -> str:
    """With prefix matching, a deeper paragraph number counts toward the scored paragraph above it:
    '2.2.F.2.e' -> '2.2.F.2' when '2.2.F.2' is labelled. Without it, the section is used as given."""
    if not keys:
        return sec
    parts = sec.strip().rstrip(".").split(".")
    for n in range(len(parts), 0, -1):
        cand = ".".join(parts[:n])
        if cand in keys:
            return cand
    return sec


def section_status(findings: list[dict], keys: set[str] | None = None) -> dict[str, str]:
    """Several requirements can share a paragraph; the paragraph takes the worst status."""
    out: dict[str, str] = {}
    for f in findings:
        sec, st = scored_section(f["requirement"]["section"], keys), f["status"]
        if sec not in out or SEVERITY.index(st) < SEVERITY.index(out[sec]):
            out[sec] = st
    return out


def check_freeze(gold_path: Path) -> str | None:
    """A blind set has <gold>_freeze.json: the git hashes of the code, labels and settings it was frozen with.
    Returns None when the checkout matches it exactly (nothing changed, nothing uncommitted), else what differs.
    Runs before any model call, so a changed checkout costs nothing."""
    import os
    import subprocess

    fz_path = gold_path.with_name(gold_path.stem + "_freeze.json")
    if not fz_path.exists():
        return None
    fz = json.loads(fz_path.read_text(encoding="utf-8"))

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()

    try:
        problems = []
        for path, want in fz["paths"].items():
            have = git("rev-parse", f"HEAD:{path}")
            if have != want:
                problems.append(f"{path} differs from the frozen version")
            elif git("status", "--porcelain", "--", path):
                problems.append(f"{path} has uncommitted changes")
    except (OSError, subprocess.CalledProcessError) as e:
        return f"could not read git to verify the freeze ({e})"
    for var, want in fz.get("settings", {}).items():  # the run uses the frozen settings, whatever the shell has
        os.environ.setdefault(var, want)
        if os.environ[var] != want:
            problems.append(f"{var} is set to {os.environ[var]!r}; the freeze uses {want!r}")
    if problems:
        return "; ".join(problems)
    print(f"Frozen code verified: commit {fz['commit'][:12]}, frozen {fz['frozen_at']}; settings "
          + ", ".join(f"{k}={v}" for k, v in fz.get("settings", {}).items()))
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gold", default=str(ROOT / "eval" / "gold" / "project_alpha_compliance.json"))
    a = ap.parse_args()
    bad = check_freeze(Path(a.gold))
    if bad:
        print(f"NOT RUN: this is a blind set and the checkout does not match its freeze record: {bad}")
        return 2
    try:
        return score(a)
    except BudgetExceeded as e:
        print(f"STOPPED, NOT SCORED: {e}. Nothing past the cap was spent.")
        return 3


def score(a) -> int:
    gold = json.loads(Path(a.gold).read_text(encoding="utf-8"))
    spec = str(ROOT / gold["spec"])
    sub_dir = Path(spec.split("#")[0]).parents[1] / "submittals"
    sellers = gold.get("sellers", {})

    def seller_docs(vendor: str) -> list[str]:
        if vendor in sellers:
            return [str(ROOT / d) for d in sellers[vendor]["docs"]]
        return [str(sub_dir / f"{vendor}.md")]

    llm = default_llm()  # PROCURA_BACKEND=local scores the open-weight model on the same gold answers
    extraction = api.run_extract_requirements(spec, llm=llm)["result"]
    reqs = extraction["requirements"]

    tot = dict(n=0, correct=0, gold_prob=0, caught=0, flagged=0, flagged_ok=0, false_approve=0,
               unverified=0, evidence=0, rechecked=0)
    rows = []
    recheck_cache: dict[Path, list[str]] = {}
    recheck_bad: list[str] = []
    for vendor, labels in gold["vendors"].items():
        out = api.run_compliance(spec, seller_docs(vendor), vendor, requirements=reqs, llm=llm)
        got = section_status(out["result"]["findings"], set(labels) if gold.get("match") == "prefix" else None)
        # second opinion on every quote Procura trusted, from code that shares nothing with procura/grounding.py
        doc_files = {Path(d.split("#")[0]).stem: Path(d.split("#")[0]) for d in [spec, *seller_docs(vendor)]}
        for s in recheck.sources(out):
            if s.get("verified") is True and s.get("quote") and s.get("page") and s["doc_id"] in doc_files:
                path = doc_files[s["doc_id"]]
                if path not in recheck_cache:
                    recheck_cache[path] = recheck.read_pages(path)
                ok, why = recheck.on_page(recheck_cache[path], int(s["page"]), s["quote"])
                tot["rechecked"] += 1
                if not ok:
                    recheck_bad.append(f"  {vendor} {s['doc_id']} p{s['page']}: {why}: {s['quote'][:100]!r}")
        for f in out["result"]["findings"]:
            for e in f["evidence"]:
                tot["evidence"] += 1
                tot["unverified"] += not e["verified"]
        for sec, want in labels.items():
            want_set = set(want) if isinstance(want, list) else {want}
            have = got.get(sec, "not_extracted")
            ok = have in want_set
            tot["n"] += 1
            tot["correct"] += ok
            gold_problem = bool(want_set & PROBLEM) and "complies" not in want_set
            if gold_problem:
                tot["gold_prob"] += 1
                tot["caught"] += have in PROBLEM | {"needs_review"}
                tot["false_approve"] += have == "complies"
            if have in PROBLEM:
                tot["flagged"] += 1
                tot["flagged_ok"] += bool(want_set & PROBLEM)
            if not ok:
                rows.append(f"  {vendor:22s} {sec:6s} want {sorted(want_set)} got {have}")

    pct = lambda a, b: f"{100 * a / b:.1f}%" if b else "n/a"  # noqa: E731
    print(f"Model: {llm.usage.model}  effort: {getattr(llm, 'effort', 'n/a (local)')}  time: {llm.usage.latency_s:.0f} s")
    print(f"Paragraphs scored:      {tot['n']}")
    print(f"Status accuracy:        {pct(tot['correct'], tot['n'])}")
    print(f"Problem recall:         {pct(tot['caught'], tot['gold_prob'])}")
    print(f"Problem precision:      {pct(tot['flagged_ok'], tot['flagged'])}")
    print(f"False approvals:        {tot['false_approve']}")
    print(f"Spec coverage:          {extraction['coverage']['statement']}")
    print(f"Unverified evidence:    {tot['unverified']} of {tot['evidence']} quotes (caught, not trusted)")
    print(f"Independent re-check:   {tot['rechecked'] - len(recheck_bad)} of {tot['rechecked']} verified quotes "
          f"confirmed by eval/recheck_quotes.py")
    for line in recheck_bad:
        print(line)
    print(f"LLM calls / tokens:     {llm.usage.calls} / {llm.usage.input_tokens} in, {llm.usage.output_tokens} out")
    print(f"Cost (USD):             {llm.usage.cost_usd}")
    print(f"Total LLM latency (s):  {llm.usage.latency_s:.1f}")
    if rows:
        print("Mismatches:")
        print("\n".join(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

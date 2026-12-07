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
from procura.llm import default_llm  # noqa: E402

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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gold", default=str(ROOT / "eval" / "gold" / "project_alpha_compliance.json"))
    a = ap.parse_args()
    gold = json.loads(Path(a.gold).read_text(encoding="utf-8"))
    spec = str(ROOT / gold["spec"])
    sub_dir = Path(spec.split("#")[0]).parents[1] / "submittals"
    sellers = gold.get("sellers", {})

    def seller_docs(vendor: str) -> list[str]:
        if vendor in sellers:
            return [str(ROOT / d) for d in sellers[vendor]["docs"]]
        return [str(sub_dir / f"{vendor}.md")]

    llm = default_llm()  # PROCURA_BACKEND=local scores the open-weight model on the same gold answers
    reqs = api.run_extract_requirements(spec, llm=llm)["result"]["requirements"]

    tot = dict(n=0, correct=0, gold_prob=0, caught=0, flagged=0, flagged_ok=0, false_approve=0,
               unverified=0, evidence=0)
    rows = []
    for vendor, labels in gold["vendors"].items():
        out = api.run_compliance(spec, seller_docs(vendor), vendor, requirements=reqs, llm=llm)
        got = section_status(out["result"]["findings"], set(labels) if gold.get("match") == "prefix" else None)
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
    print(f"Unverified evidence:    {tot['unverified']} of {tot['evidence']} quotes (caught, not trusted)")
    print(f"LLM calls / tokens:     {llm.usage.calls} / {llm.usage.input_tokens} in, {llm.usage.output_tokens} out")
    print(f"Cost (USD):             {llm.usage.cost_usd}")
    print(f"Total LLM latency (s):  {llm.usage.latency_s:.1f}")
    if rows:
        print("Mismatches:")
        print("\n".join(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

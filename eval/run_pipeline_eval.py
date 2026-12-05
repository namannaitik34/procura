"""End-to-end chain on real model: compliance per vendor -> bid leveling -> compare with gold.

    python eval/run_pipeline_eval.py [--gold eval/gold/project_alpha_bids.json]

This is also the demo: it is exactly what Amber would do for "award the switchboard package".
Total tolerance exists because the model may classify a borderline scope item differently
(e.g. 'clarified' vs 'not_addressed'), which moves a plug by a few thousand dollars.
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gold", default=str(ROOT / "eval" / "gold" / "project_alpha_bids.json"))
    a = ap.parse_args()
    gold = json.loads(Path(a.gold).read_text(encoding="utf-8"))
    p = lambda rel: str(ROOT / rel)  # noqa: E731

    llm = default_llm()  # PROCURA_BACKEND=local scores the open-weight model on the same gold answers
    reqs = api.run_extract_requirements(p(gold["spec"]), llm=llm)["result"]["requirements"]
    compliance = {}
    for vid, g in gold["vendors"].items():
        env = api.run_compliance(p(gold["spec"]), [p(g["submittal"])], vid, requirements=reqs, llm=llm)
        compliance[vid] = env
        print(f"[compliance] {vid}: {env['result']['recommendation']}, "
              f"critical {env['result']['critical_deviations']}")

    bids = [{"vendor_id": vid, "bid_path": p(g["bid"])} for vid, g in gold["vendors"].items()]
    out = api.run_level_bids(bids, p(gold["checklist"]), compliance, llm=llm)
    rep = out["result"]
    got = {v["vendor_id"]: v for v in rep["vendors"]}

    checks: list[tuple[str, bool]] = []
    tol = gold["total_tolerance_usd"]
    for vid, g in gold["vendors"].items():
        v = got[vid]
        tot = v["adjusted_total_usd"]
        checks.append((f"{vid} adjusted total {tot} ~ {g['adjusted_total_usd']}",
                       tot is not None and abs(tot - g["adjusted_total_usd"]) <= tol))
        want_el = g["eligibility"] if isinstance(g["eligibility"], list) else [g["eligibility"]]
        checks.append((f"{vid} eligibility {v['award_eligibility']} in {want_el}",
                       v["award_eligibility"] in want_el))
        kinds = {r["kind"] for r in v["risks"]}
        for k in g["must_flag"]:
            checks.append((f"{vid} flags {k}", k in kinds))
    checks.append((f"recommended {rep['recommended_vendor_id']}",
                   rep["recommended_vendor_id"] == gold["recommended_vendor_id"]))
    checks.append((f"runner-up {rep['runner_up_vendor_id']}",
                   rep["runner_up_vendor_id"] == gold["runner_up_vendor_id"]))

    passed = sum(ok for _, ok in checks)
    print()
    for name, ok in checks:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    print(f"\n{passed}/{len(checks)} checks passed")
    print("Award reasons:")
    for r in rep["award_reasons"]:
        print(f"  - {r}")
    print(f"\nModel {llm.usage.model} | calls {llm.usage.calls} | tokens {llm.usage.input_tokens} in / "
          f"{llm.usage.output_tokens} out | cost ${llm.usage.cost_usd} | LLM time {llm.usage.latency_s:.0f}s")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())

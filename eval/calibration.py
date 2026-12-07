"""Confidence calibration: when Procura says 95%, is it right 95% of the time?

Confidence is set by code from the evidence (procura/specialists/compliance.py, CONF), never by the model. This script
checks those numbers against the hand labels, on every labelled real-model run in the log, and asks the question
that matters for a buyer: are the errors the ones handed to a person?

    python eval/calibration.py --collect     # read runs/ (not in git) -> eval/calibration_data.jsonl (in git)
    python eval/calibration.py               # report from eval/calibration_data.jsonl -> eval/results/calibration.txt

Unit: one scored spec paragraph for one seller, exactly as the compliance eval scores it (the paragraph takes its
worst finding's status). Its confidence is the lowest confidence among the findings that set that status; it was
handed to a person if any of its findings was.

Roles, fixed before looking at the numbers:
  * dev       - sets the code was built or fixed on: Project Alpha, the real switchboard practice set, and every
                Project Beta run after the first (fixes were made after seeing Beta's first run)
  * held_out  - first look only: Project Beta's first run (frozen code) and the blind real sets (generator,
                transformer, UPS)
A change to the confidence table may be fitted on dev and must then be judged on held_out, never the reverse.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))
from run_compliance_eval import PROBLEM, SEVERITY, scored_section  # noqa: E402

DATA = ROOT / "eval" / "calibration_data.jsonl"
GOLD = {  # spec path ending -> gold file
    "project_alpha/spec/262413_switchboards.md": "project_alpha_compliance.json",
    "project_beta/spec/263213_engine_generators.md": "project_beta_compliance.json",
    "real/raw/uh_262413/spec.pdf": "real_swbd_compliance.json",
    "real/raw/cps_263213/spec.pdf#pages=5-17": "real_gen_compliance.json",
    "real/raw/cps_262200/spec.pdf#pages=4-5": "real_xfmr_compliance.json",
    "real/raw/cps_263353/spec.pdf#pages=6-9": "real_ups_compliance.json",
}
GAP_S = 3600  # runs of one set more than an hour apart are separate eval runs
BLIND = {"real_gen_compliance.json", "real_xfmr_compliance.json", "real_ups_compliance.json"}  # first look only


def _gold_for(spec: str) -> str | None:
    spec = spec.replace("\\", "/")
    return next((g for k, g in GOLD.items() if spec.endswith(k)), None)


def collect(runs_dir: Path) -> list[dict]:
    """Every labelled real-model compliance run in the log, reduced to one record per scored paragraph."""
    golds = {g: json.loads((ROOT / "eval/gold" / g).read_text(encoding="utf-8")) for g in GOLD.values()}
    entries = []
    for line in (runs_dir / "actions.jsonl").read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        model = (e.get("meta") or {}).get("model")
        g = _gold_for(str((e.get("inputs") or {}).get("spec", "")))
        if e.get("specialist") != "spec_compliance" or not model or not g:
            continue
        if e["inputs"].get("vendor") not in golds[g]["vendors"] or not (runs_dir / f"{e['run_id']}.json").exists():
            continue
        entries.append((g, model, e))
    entries.sort(key=lambda x: x[2]["at"])
    # group into eval runs: same gold and model, within GAP_S of the previous seller
    group_of, last = {}, {}
    n_group: dict[tuple, int] = defaultdict(int)
    for g, model, e in entries:
        t = datetime.fromisoformat(e["at"]).timestamp()
        k = (g, model)
        if k not in last or t - last[k] > GAP_S or e["inputs"]["vendor"] in group_of.get((k, n_group[k]), set()):
            n_group[k] += 1
        group_of.setdefault((k, n_group[k]), set()).add(e["inputs"]["vendor"])
        last[k] = t
        e["_run"] = n_group[k]
    out = []
    for g, model, e in entries:
        gold = golds[g]
        labels = gold["vendors"][e["inputs"]["vendor"]]
        keys = set(labels) if gold.get("match") == "prefix" else None
        env = json.loads((runs_dir / f"{e['run_id']}.json").read_text(encoding="utf-8"))
        by_sec: dict[str, list[dict]] = defaultdict(list)
        for f in env["result"]["findings"]:
            by_sec[scored_section(f["requirement"]["section"], keys)].append(f)
        first_beta = g == "project_beta_compliance.json" and e["_run"] == 1
        role = "held_out" if g in BLIND or first_beta else "dev"
        for sec, want in labels.items():
            fs = by_sec.get(sec)
            if not fs:
                continue  # not extracted: no confidence to calibrate (the eval counts it wrong)
            worst = min((f["status"] for f in fs), key=SEVERITY.index)
            want_set = set(want) if isinstance(want, list) else {want}
            out.append({
                "set": g.removesuffix(".json"), "model": model, "run": e["_run"], "role": role,
                "vendor": e["inputs"]["vendor"], "paragraph": sec, "status": worst, "gold": sorted(want_set),
                "correct": worst in want_set,
                "false_approval": worst == "complies" and bool(want_set & PROBLEM) and "complies" not in want_set,
                "confidence": min(f["confidence"] for f in fs if f["status"] == worst),
                "evidence_level": min((f for f in fs if f["status"] == worst), key=lambda f: f["confidence"])
                ["evidence_level"],
                "handed_off": any(f.get("needs_human") for f in fs) or worst == "needs_review",
            })
    return out


def rescore(rows: list[dict]) -> list[dict]:
    """The same findings with today's confidence table (the runs were recorded with the table of their day)."""
    sys.path.insert(0, str(ROOT))
    from procura.schemas import EvidenceLevel
    from procura.specialists.compliance import CONF

    out = []
    for r in rows:
        c = CONF[EvidenceLevel(r["evidence_level"])]
        out.append({**r, "confidence": min(c, 0.4) if r["status"] == "needs_review" else c})
    return out


def _bins(rows: list[dict]) -> list[tuple[str, int, float, float]]:
    """(confidence band, n, mean stated confidence, observed accuracy)."""
    edges = [(0.0, 0.5), (0.5, 0.75), (0.75, 0.85), (0.85, 0.935), (0.935, 1.01)]
    out = []
    for lo, hi in edges:
        b = [r for r in rows if lo <= r["confidence"] < hi]
        if b:
            out.append((f"{lo:.2f}-{min(hi, 1):.2f}", len(b), sum(r["confidence"] for r in b) / len(b),
                        sum(r["correct"] for r in b) / len(b)))
    return out


def summary(rows: list[dict]) -> dict:
    n = len(rows)
    if not n:
        return {"n": 0}
    # calibration is measured on decided answers; needs_review is a hand-off, and its 0.4 is not a probability
    decided = [r for r in rows if r["status"] != "needs_review"]
    bins = _bins(decided)
    ece = sum(k * abs(c - a) for _, k, c, a in bins) / max(len(decided), 1)
    wrong = [r for r in rows if not r["correct"]]
    auto = [r for r in rows if not r["handed_off"]]
    return {
        "n": n, "accuracy": sum(r["correct"] for r in rows) / n,
        "decided": len(decided), "decided_accuracy": sum(r["correct"] for r in decided) / max(len(decided), 1),
        "mean_confidence": sum(r["confidence"] for r in decided) / max(len(decided), 1), "ece": ece, "bins": bins,
        "wrong": len(wrong), "wrong_handed_off": sum(r["handed_off"] for r in wrong),
        "auto": len(auto), "auto_accuracy": (sum(r["correct"] for r in auto) / len(auto)) if auto else None,
        "false_approvals": sum(r["false_approval"] for r in rows),
        "false_approvals_handed_off": sum(r["false_approval"] and r["handed_off"] for r in rows),
        "by_level": {lv: (len(b), sum(r["correct"] for r in b) / len(b), sum(r["confidence"] for r in b) / len(b))
                     for lv in ("exact", "normalized", "textual", "none", "inferred")
                     if (b := [r for r in rows if r["evidence_level"] == lv])},
        "by_status": {st: (len(b), sum(r["correct"] for r in b) / len(b))
                      for st in SEVERITY if (b := [r for r in rows if r["status"] == st])},
    }


def report(rows: list[dict]) -> str:
    def pct(x):
        return "  -  " if x is None else f"{x * 100:5.1f}%"

    lines = ["Confidence calibration (eval/calibration.py), from eval/calibration_data.jsonl", ""]
    groups = [("All cloud runs, dev", lambda r: r["role"] == "dev" and not r["model"].startswith("local")),
              ("All cloud runs, held out", lambda r: r["role"] == "held_out" and not r["model"].startswith("local"))]
    sets = sorted({(r["set"], r["model"], r["role"]) for r in rows})
    groups += [(f"{s} | {m} | {role}", lambda r, s=s, m=m, role=role: (r["set"], r["model"], r["role"]) == (s, m, role))
               for s, m, role in sets]
    now = rescore(rows)
    for title, pred in groups:
        sm = summary([r for r in rows if pred(r)])
        if not sm["n"]:
            continue
        sn = summary([r for r in now if pred(r)])
        lines += [f"== {title}", f"  paragraphs {sm['n']}  accuracy {pct(sm['accuracy'])}; decided (not needs_review) "
                  f"{sm['decided']}, right {pct(sm['decided_accuracy'])}, mean stated confidence "
                  f"{pct(sm['mean_confidence'])}, calibration error (ECE) {sm['ece'] * 100:.1f} points",
                  f"  wrong {sm['wrong']}, of which handed to a person {sm['wrong_handed_off']}; "
                  f"not handed off {sm['auto']}, right {pct(sm['auto_accuracy'])}; "
                  f"false approvals {sm['false_approvals']} (handed off {sm['false_approvals_handed_off']})",
                  f"  with today's confidence table: mean stated {pct(sn['mean_confidence'])}, calibration error "
                  f"{sn['ece'] * 100:.1f} points",
                  "  decided answers by band  n   stated   observed   (as recorded)"]
        lines += [f"  {b:<22} {k:4d}   {pct(c)}   {pct(a)}" for b, k, c, a in sm["bins"]]
        lines += ["  decided answers by band  n   stated   observed   (today's table)"]
        lines += [f"  {b:<22} {k:4d}   {pct(c)}   {pct(a)}" for b, k, c, a in sn["bins"]]
        lines += ["  by evidence level: " + "; ".join(f"{lv} {k} at {pct(c)} stated, {pct(a)} right"
                                                      for lv, (k, a, c) in sm["by_level"].items()),
                  "  by status: " + "; ".join(f"{st} {k}, {pct(a)} right" for st, (k, a) in sm["by_status"].items()),
                  ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--collect", action="store_true", help="rebuild the data file from runs/")
    ap.add_argument("--runs", default=str(ROOT / "runs"))
    ap.add_argument("--out", default=str(ROOT / "eval/results/calibration.txt"))
    a = ap.parse_args(argv)
    if a.collect:
        rows = collect(Path(a.runs))
        DATA.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        print(f"{len(rows)} paragraph records -> {DATA.relative_to(ROOT)}")
    rows = [json.loads(x) for x in DATA.read_text(encoding="utf-8").splitlines() if x.strip()]
    text = report(rows)
    Path(a.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

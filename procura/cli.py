"""Command line:  procura compliance --spec S --submittal F [--submittal F2] --vendor NAME"""

from __future__ import annotations

import argparse
import json
import sys

from . import api


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="procura")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("compliance", help="check a submittal against a spec section")
    c.add_argument("--spec", required=True)
    c.add_argument("--submittal", action="append", required=True)
    c.add_argument("--vendor", required=True)
    c.add_argument("--package", default="")

    r = sub.add_parser("requirements", help="extract requirements from a spec section")
    r.add_argument("--spec", required=True)

    b = sub.add_parser("level", help="level bids for one package")
    b.add_argument("--checklist", required=True)
    b.add_argument("--bid", action="append", required=True, metavar="VENDOR_ID=PATH")
    b.add_argument("--compliance", action="append", default=[], metavar="VENDOR_ID=ENVELOPE.json",
                   help="compliance Envelope JSON saved from `procura compliance`")

    lt = sub.add_parser("leadtime", help="forecast arrival for one procurement-log item")
    lt.add_argument("--log", required=True)
    lt.add_argument("--tag", required=True)
    lt.add_argument("--as-of")

    dr = sub.add_parser("risk", help="rank delivery risks across schedule and procurement log")
    dr.add_argument("--schedule", required=True)
    dr.add_argument("--log", required=True)
    dr.add_argument("--as-of")
    dr.add_argument("--leveling", help="level_bids Envelope JSON")
    dr.add_argument("--leveling-tag", help="equipment tag the leveled package is for, e.g. MSB-1")
    dr.add_argument("--buffer-days", type=int, default=14)

    pq = sub.add_parser("prequal", help="pre-qualify one seller from its company papers")
    pq.add_argument("--doc", action="append", required=True, help="questionnaire, insurance certificate, ...")
    pq.add_argument("--vendor-id", required=True)
    pq.add_argument("--vendor", default="")
    pq.add_argument("--criteria", help="criteria JSON (default: data/reference/prequal_criteria.json)")
    pq.add_argument("--as-of")
    pq.add_argument("--required-through", help="ISO date insurance must stay in force until")
    pq.add_argument("--leveling", help="level_bids Envelope JSON, for the bonding check and the award check")

    fp = sub.add_parser("products", help="find equivalent products from other manufacturers")
    fp.add_argument("--spec", required=True)
    fp.add_argument("--item", required=True, help="what is needed, e.g. '4000 A 480 V switchboard'")
    fp.add_argument("--unavailable", default="", help="the late or unavailable product")
    fp.add_argument("--exclude", action="append", default=[], help="manufacturer to leave out (repeatable)")
    fp.add_argument("--requirements", help="spec_requirements Envelope JSON, to skip extraction")
    fp.add_argument("--max", type=int, default=3)
    fp.add_argument("--library", help="search this folder instead of the web")

    fv = sub.add_parser("suppliers", help="find new suppliers or subcontractors from public information")
    fv.add_argument("--trade", required=True)
    fv.add_argument("--region", default="")
    fv.add_argument("--must-have", action="append", default=[])
    fv.add_argument("--exclude", action="append", default=[], help="company already known (repeatable)")
    fv.add_argument("--library", help="search this folder instead of the web")

    it = sub.add_parser("interfaces", help="check the connections between packages (fault duty, voltage, ...)")
    it.add_argument("--project", required=True, help='JSON: {"packages": [{"tag", "kind", "docs": [...]}], '
                    '"links": [[source, load], ...], "utility_fault_mva": optional}')
    it.add_argument("--ratings", help="a previous interfaces result JSON: re-check its ratings without reading")

    rv = sub.add_parser("review", help="record a named reviewer's decision on a finding of a saved run "
                        "(with only the run id: show what is still open)")
    rv.add_argument("run_id")
    rv.add_argument("--item", help="req_id or crit_id of the finding")
    rv.add_argument("--reviewer", default="", help="the person deciding, by name")
    g = rv.add_mutually_exclusive_group()
    g.add_argument("--accept", action="store_true", help="the model's status stands")
    g.add_argument("--override", metavar="STATUS", help="set the final status (needs --reason)")
    rv.add_argument("--reason", default="")

    ex = sub.add_parser("export", help="write a saved run and its reviewer decisions to Excel")
    ex.add_argument("run_id")
    ex.add_argument("--out", required=True, help="e.g. review.xlsx")

    rs = sub.add_parser("revisions", help="what changed between two revisions of a seller's submittal (no model call)")
    rs.add_argument("--old", help="compliance run id or Envelope JSON for revision A")
    rs.add_argument("--new", help="compliance run id or Envelope JSON for revision B")
    rs.add_argument("--old-doc", action="append", default=[], help="revision A submittal document (repeatable)")
    rs.add_argument("--new-doc", action="append", default=[], help="revision B submittal document (repeatable)")

    a = p.parse_args(argv)
    from .offline import enforce_if_offline

    enforce_if_offline()
    if a.cmd == "products":
        reqs = None
        if a.requirements:
            with open(a.requirements, encoding="utf-8") as f:
                d = json.load(f)
            reqs = d["result"]["requirements"] if "result" in d else d
        out = api.run_product_discovery(a.spec, a.item, a.unavailable, a.exclude, reqs, a.max, a.library)
        json.dump(out, sys.stdout, indent=2)
        print()
        return 0
    if a.cmd == "suppliers":
        out = api.run_vendor_discovery(a.trade, a.region, a.must_have, a.exclude, library=a.library)
        json.dump(out, sys.stdout, indent=2)
        print()
        return 0
    if a.cmd == "revisions":
        out = api.run_compare_revisions(a.old, a.new, a.old_doc or None, a.new_doc or None)
        json.dump(out, sys.stdout, indent=2, ensure_ascii=False)
        print()
        return 1 if "error" in out else 0
    if a.cmd in ("review", "export"):
        if a.cmd == "export":
            out = api.run_export_review(a.run_id, a.out)
        elif a.item is None:
            out = api.run_review(a.run_id)
        else:
            action = "override" if a.override else "accept" if a.accept else ""
            out = api.run_review(a.run_id, a.item, a.reviewer, action, a.override, a.reason)
        json.dump(out, sys.stdout, indent=2, ensure_ascii=False)
        print()
        return 1 if "error" in out else 0
    if a.cmd == "interfaces":
        with open(a.project, encoding="utf-8") as f:
            proj = json.load(f)
        ratings = None
        if a.ratings:
            with open(a.ratings, encoding="utf-8") as f:
                ratings = json.load(f)["result"]["ratings"]
        out = api.run_interface_check(proj["packages"], proj["links"], proj.get("utility_fault_mva"),
                                      proj.get("motor_contribution_a"), ratings)
        json.dump(out, sys.stdout, indent=2)
        print()
        return 0
    if a.cmd == "leadtime":
        out = api.run_lead_time(a.log, a.tag, a.as_of)
    elif a.cmd == "risk":
        lev = None
        if a.leveling:
            with open(a.leveling, encoding="utf-8") as f:
                lev = json.load(f)
        out = api.run_delivery_risk(a.schedule, a.log, a.as_of, lev, a.leveling_tag, a.buffer_days)
    elif a.cmd == "prequal":
        lev = None
        if a.leveling:
            with open(a.leveling, encoding="utf-8") as f:
                lev = json.load(f)
        out = api.run_prequalification(a.doc, a.vendor_id, a.vendor, a.criteria, a.as_of, a.required_through, lev)
    elif a.cmd == "compliance":
        out = api.run_compliance(a.spec, a.submittal, a.vendor, a.package)
    elif a.cmd == "level":
        bids = [dict(zip(("vendor_id", "bid_path"), x.split("=", 1))) for x in a.bid]
        comp = {}
        for x in a.compliance:
            vid, path = x.split("=", 1)
            with open(path, encoding="utf-8") as f:
                comp[vid] = json.load(f)
        out = api.run_level_bids(bids, a.checklist, comp or None)
    else:
        out = api.run_extract_requirements(a.spec)
    json.dump(out, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

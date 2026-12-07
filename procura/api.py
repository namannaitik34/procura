"""Plain-Python entry points shared by the MCP server and the CLI."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from .coverage import spec_coverage
from .ingest import load_document
from .llm import LLM, default_llm
from .runlog import record
from .schemas import Envelope, Requirement
from .specialists import compliance


def run_compliance(
    spec_path: str,
    submittal_paths: list[str],
    vendor: str,
    package: str = "",
    requirements: list[dict] | None = None,
    llm: LLM | None = None,
    include_eligibility: bool = False,
) -> dict[str, Any]:
    llm = llm or default_llm()
    m = llm.usage.mark()
    spec = load_document(spec_path)
    subs = [load_document(p) for p in submittal_paths]
    reqs = [Requirement.model_validate(r) for r in requirements] if requirements else None
    env: Envelope = compliance.check_compliance(spec, subs, llm, vendor=vendor, package=package, requirements=reqs,
                                                include_eligibility=include_eligibility)
    out = env.model_dump(mode="json")
    out["run_id"] = record(
        compliance.SPECIALIST,
        {"spec": spec_path, "submittals": submittal_paths, "vendor": vendor, "package": package},
        out, llm.usage.since(m).log,
    )
    return out


def run_level_bids(
    bids: list[dict[str, str]],
    checklist_path: str,
    compliance: dict[str, dict] | None = None,
    package: str = "",
    llm: LLM | None = None,
) -> dict[str, Any]:
    """bids: [{"vendor_id": ..., "bid_path": ...}]; compliance: {vendor_id: compliance Envelope}."""
    from .specialists import bid_leveling

    llm = llm or default_llm()
    m = llm.usage.mark()
    pkg, checklist = bid_leveling.load_checklist(checklist_path)
    docs = [(b["vendor_id"], load_document(b["bid_path"])) for b in bids]
    env = bid_leveling.level_bids(docs, checklist, llm, package=package or pkg, compliance=compliance)
    out = env.model_dump(mode="json")
    out["run_id"] = record(
        bid_leveling.SPECIALIST,
        {"bids": bids, "checklist": checklist_path, "compliance_vendors": sorted((compliance or {}).keys())},
        out, llm.usage.since(m).log,
    )
    return out


def run_build_checklist(spec_path: str, out_path: str, package: str = "", llm: LLM | None = None) -> dict[str, Any]:
    """Build the bid-leveling scope checklist from the spec's own item list (when the buyer uploaded none) and save
    it as JSON at out_path. Every item quotes the spec; the code drops any item whose quote it cannot find."""
    import json
    import time

    from .specialists import bid_leveling

    llm = llm or default_llm()
    m = llm.usage.mark()
    t0 = time.perf_counter()
    spec = load_document(spec_path)
    items, sources, dropped = bid_leveling.checklist_from_spec(spec, llm)
    Path(out_path).write_text(json.dumps({
        "package": package or spec.title,
        "_about": "Built automatically from the spec by Procura. Every item quotes the spec (see sources).",
        "items": [i.model_dump() for i in items],
        "sources": [s.model_dump(mode="json") for s in sources],
    }, indent=2, ensure_ascii=False), encoding="utf-8")
    u = llm.usage.since(m)
    out = {"specialist": "scope_checklist", "result": {"items": len(items), "dropped": dropped, "path": out_path},
           "sources": [s.model_dump(mode="json") for s in sources], "confidence": 1.0 if not dropped else 0.8,
           "needs_human": bool(dropped), "human_review_reasons": dropped,
           "meta": {"model": u.model, "input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
                    "cost_usd": u.cost_usd, "latency_s": round(time.perf_counter() - t0, 2), "llm_calls": u.calls}}
    out["run_id"] = record("scope_checklist", {"spec": spec_path, "out": out_path}, out, u.log)
    return out


REFERENCE_DIR = Path(__file__).resolve().parents[1] / "data" / "reference"


def _refs(history_path: str | None, cycles_path: str | None):
    from .tables import load_table

    return (load_table(history_path or REFERENCE_DIR / "lead_time_history.csv"),
            load_table(cycles_path or REFERENCE_DIR / "submittal_cycles.csv"))


def _as_of(as_of: str | None) -> date:
    return date.fromisoformat(as_of) if as_of else date.today()


def run_lead_time(
    procurement_log_path: str,
    tag: str,
    as_of: str | None = None,
    history_path: str | None = None,
    cycles_path: str | None = None,
) -> dict[str, Any]:
    from .schemas import Envelope, RunMeta
    from .specialists.lead_time import LeadItem, forecast
    from .tables import load_table, norm_tag

    hist, cyc = _refs(history_path, cycles_path)
    rows = [r for r in load_table(procurement_log_path) if norm_tag(r.get("tag")) == norm_tag(tag)]
    if not rows:
        env = Envelope(specialist="lead_time", result={"error": f"tag '{tag}' not found in procurement log"},
                       confidence=0.0, needs_human=True, human_review_reasons=[f"tag '{tag}' not found"])
    else:
        fc = forecast(LeadItem.from_row(rows[0]), hist, cyc, _as_of(as_of)).result
        env = Envelope(specialist="lead_time", result=fc.model_dump(mode="json"), sources=fc.sources,
                       confidence=fc.confidence, needs_human=fc.needs_human,
                       human_review_reasons=fc.drivers if fc.needs_human else [],
                       meta=RunMeta(model="none (deterministic Monte Carlo)"))
    out = env.model_dump(mode="json")
    out["run_id"] = record("lead_time", {"log": procurement_log_path, "tag": tag, "as_of": as_of}, out, [])
    return out


def run_delivery_risk(
    schedule_path: str,
    procurement_log_path: str,
    as_of: str | None = None,
    leveling: dict | None = None,
    leveling_tag: str | None = None,
    receiving_buffer_days: int = 14,
    history_path: str | None = None,
    cycles_path: str | None = None,
) -> dict[str, Any]:
    from .specialists import delivery_risk
    from .tables import load_table

    hist, cyc = _refs(history_path, cycles_path)
    env = delivery_risk.assess(
        load_table(schedule_path), load_table(procurement_log_path), hist, cyc, _as_of(as_of),
        receiving_buffer_days=receiving_buffer_days, leveling=leveling, leveling_tag=leveling_tag,
    )
    out = env.model_dump(mode="json")
    out["run_id"] = record(delivery_risk.SPECIALIST,
                           {"schedule": schedule_path, "log": procurement_log_path, "as_of": as_of,
                            "leveling_tag": leveling_tag, "with_leveling": leveling is not None}, out, [])
    return out


def run_extract_requirements(spec_path: str, llm: LLM | None = None) -> dict[str, Any]:
    import time

    llm = llm or default_llm()
    t0 = time.perf_counter()
    m = llm.usage.mark()
    spec = load_document(spec_path)
    reqs, rejected = compliance.extract_requirements(spec, llm)
    cov = spec_coverage(spec, reqs)
    reasons = rejected + ([f"Spec coverage: {cov['statement']}"] if cov["uncovered"] else [])
    env = Envelope(
        specialist="spec_requirements",
        result={"spec_doc_id": spec.doc_id, "requirements": [r.model_dump(mode="json") for r in reqs],
                "rejected": rejected, "coverage": cov},
        sources=[r.source for r in reqs],
        confidence=1.0 if not rejected else round(len(reqs) / (len(reqs) + len(rejected)), 2),
        needs_human=bool(reasons),
        human_review_reasons=reasons,
        meta=compliance._meta(llm, t0, m),
    )
    out = env.model_dump(mode="json")
    out["run_id"] = record("spec_requirements", {"spec": spec_path}, out, llm.usage.since(m).log)
    return out


PREQUAL_CRITERIA = REFERENCE_DIR / "prequal_criteria.json"


def run_prequalification(
    document_paths: list[str],
    vendor_id: str,
    vendor: str = "",
    criteria_path: str | None = None,
    as_of: str | None = None,
    required_through: str | None = None,
    leveling: dict | None = None,
    llm: LLM | None = None,
) -> dict[str, Any]:
    """Pre-qualify one seller from its company papers. criteria_path defaults to the standard criteria; leveling
    (a level_bids Envelope) adds the bonding-vs-bid check and says whether the recommended award can stand."""
    from .specialists import prequalification as pq

    llm = llm or default_llm()
    m = llm.usage.mark()
    _, criteria = pq.load_criteria(criteria_path or PREQUAL_CRITERIA)
    docs = [load_document(p) for p in document_paths]
    env = pq.prequalify(docs, criteria, llm, vendor_id=vendor_id, vendor=vendor or vendor_id, as_of=_as_of(as_of),
                        required_through_date=required_through, leveling=leveling)
    out = env.model_dump(mode="json")
    out["run_id"] = record(pq.SPECIALIST, {"documents": document_paths, "vendor_id": vendor_id,
                                           "criteria": str(criteria_path or PREQUAL_CRITERIA), "as_of": as_of,
                                           "with_leveling": leveling is not None}, out, llm.usage.since(m).log)
    return out


def run_interface_check(
    packages: list[dict[str, Any]],
    links: list[list[str]],
    utility_fault_mva: float | None = None,
    motor_contribution_a: float | None = None,
    ratings: list[dict[str, Any]] | None = None,
    llm: LLM | None = None,
) -> dict[str, Any]:
    """Check the connections between packages. packages: [{"tag": "XFMR-1", "kind": "transformer", "docs": [paths]}];
    links: [[source_tag, load_tag], ...]. ratings: a previous run's result.ratings, to re-check without reading."""
    from .schemas import Rating
    from .specialists import interfaces

    llm = llm or default_llm()
    m = llm.usage.mark()
    docs = {} if ratings is not None else {p["tag"]: [load_document(d) for d in p.get("docs", [])] for p in packages}
    env = interfaces.check_interfaces(
        packages, docs, links, llm, utility_fault_mva=utility_fault_mva, motor_contribution_a=motor_contribution_a,
        ratings=None if ratings is None else [Rating.model_validate(r) for r in ratings])
    out = env.model_dump(mode="json")
    out["run_id"] = record(interfaces.SPECIALIST, {"packages": packages, "links": links,
                                                   "utility_fault_mva": utility_fault_mva,
                                                   "motor_contribution_a": motor_contribution_a,
                                                   "reused_ratings": ratings is not None}, out, llm.usage.since(m).log)
    return out


def run_product_discovery(
    spec_path: str,
    item: str,
    unavailable: str = "",
    exclude_makers: list[str] | None = None,
    requirements: list[dict] | None = None,
    max_candidates: int = 3,
    library: str | None = None,
    package: str = "",
    llm: LLM | None = None,
    searcher=None,
) -> dict[str, Any]:
    """Find equivalent products from other manufacturers and check each data sheet against the spec's product
    lines. Searches the web, or the local library when offline or when `library` (a folder) is given."""
    from .specialists import product_discovery as pd
    from .web import default_searcher

    llm = llm or default_llm()
    searcher = searcher or default_searcher(library, kind="products")
    m = llm.usage.mark()
    spec = load_document(spec_path)
    if requirements:
        reqs = [Requirement.model_validate(r) for r in requirements]
    else:
        reqs, _ = compliance.extract_requirements(spec, llm)
    env = pd.discover_products(spec, reqs, llm, searcher, item=item, unavailable=unavailable,
                               exclude_makers=exclude_makers, max_candidates=max_candidates, package=package)
    out = env.model_dump(mode="json")
    out["run_id"] = record(pd.SPECIALIST, {"spec": spec_path, "item": item, "unavailable": unavailable,
                                           "exclude_makers": exclude_makers or [], "searched_in": searcher.name,
                                           "queries": searcher.usage.queries}, out, llm.usage.since(m).log)
    return out


def run_vendor_discovery(
    trade: str,
    region: str = "",
    must_have: list[str] | None = None,
    exclude: list[str] | None = None,
    max_pages: int = 6,
    max_vendors: int = 10,
    library: str | None = None,
    llm: LLM | None = None,
    searcher=None,
) -> dict[str, Any]:
    """Find companies doing a trade in a region from public pages, each claim quoted and checked against the page.
    Searches the web, or the local library when offline or when `library` (a folder) is given."""
    from .specialists import vendor_discovery as vd
    from .web import default_searcher

    llm = llm or default_llm()
    searcher = searcher or default_searcher(library, kind="vendors")
    m = llm.usage.mark()
    env = vd.discover_vendors(llm, searcher, trade=trade, region=region, must_have=must_have, exclude=exclude,
                              max_pages=max_pages, max_vendors=max_vendors)
    out = env.model_dump(mode="json")
    out["run_id"] = record(vd.SPECIALIST, {"trade": trade, "region": region, "must_have": must_have or [],
                                           "exclude": exclude or [], "searched_in": searcher.name,
                                           "queries": searcher.usage.queries}, out, llm.usage.since(m).log)
    return out


# ------------------------------------------------------------------------------------------------ reviewer decisions
def run_review(run_id: str, item: str | None = None, reviewer: str = "", action: str = "", status: str | None = None,
               reason: str = "") -> dict[str, Any]:
    """Record a named person's decision on one finding of a saved run (or, with no item, show the review state)."""
    from . import reviews

    try:
        if item is None:
            env = reviews.load_run(run_id)
            return {"run_id": run_id, **reviews.reviewed(env, reviews.load_decisions(run_id))}
        return {"run_id": run_id, **reviews.record_decision(run_id, item, reviewer, action, status, reason)}
    except reviews.ReviewError as e:
        return {"run_id": run_id, "error": str(e)}


def run_export_review(run_id: str, out_path: str) -> dict[str, Any]:
    """Write a saved run, with every reviewer decision on it, to an Excel workbook."""
    from . import reviews

    try:
        env = reviews.load_run(run_id)
        decisions = reviews.load_decisions(run_id)
        path = reviews.export_xlsx(env, decisions, out_path, run_id)
        rv = reviews.reviewed(env, decisions)
    except reviews.ReviewError as e:
        return {"run_id": run_id, "error": str(e)}
    return {"run_id": run_id, "path": str(path), "open": rv["open"], "ready_to_sign": rv["ready_to_sign"],
            "final_recommendation": rv.get("final_recommendation")}


# ------------------------------------------------------------------------------------------------ resubmittals
def _load_run_or_file(ref: str) -> tuple[dict, str | None]:
    """A saved run id (runs/<id>.json) or a path to an Envelope JSON file."""
    from . import reviews

    if reviews._RUN_ID.match(ref or ""):
        return reviews.load_run(ref), ref
    with open(ref, encoding="utf-8") as f:
        env = json.load(f)
    return env, env.get("run_id")


def run_compare_revisions(old: str | None = None, new: str | None = None, old_submittals: list[str] | None = None,
                          new_submittals: list[str] | None = None) -> dict[str, Any]:
    """Revision A vs revision B of one seller's submittal. old/new: compliance run ids or Envelope JSON paths;
    old_submittals/new_submittals: the documents of each revision (for the document diff, substitutions and evidence
    that is gone). Either pair alone works. No model call."""
    from . import reviews, revisions

    old_docs = [load_document(p) for p in old_submittals] if old_submittals else None
    new_docs = [load_document(p) for p in new_submittals] if new_submittals else None
    try:
        if old and new:
            old_env, old_id = _load_run_or_file(old)
            new_env, _ = _load_run_or_file(new)
            decisions = reviews.load_decisions(old_id) if old_id else []
            return revisions.compare_runs(old_env, new_env, decisions, old_docs, new_docs, old_id)
        if old_docs and new_docs:
            docs = revisions.diff_documents(old_docs, new_docs)
            subs = docs["substitutions"]
            return {"specialist": revisions.SPECIALIST, "result": {"documents": docs}, "sources": [],
                    "confidence": 1.0, "needs_human": bool(subs),
                    "human_review_reasons": [f"Possible substitution ({s['new']['doc_id']} p{s['new']['page']}): "
                                             f"{s['substitution']}" for s in subs],
                    "meta": {"model": None, "llm_calls": 0, "cost_usd": 0.0}}
    except (reviews.ReviewError, ValueError, OSError) as e:
        return {"error": str(e)}
    return {"error": "Give both compliance runs (old and new), or the documents of both revisions, or all four."}

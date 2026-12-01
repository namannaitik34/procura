"""Plain-Python entry points shared by the MCP server and the CLI."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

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
) -> dict[str, Any]:
    llm = llm or default_llm()
    m = llm.usage.mark()
    spec = load_document(spec_path)
    subs = [load_document(p) for p in submittal_paths]
    reqs = [Requirement.model_validate(r) for r in requirements] if requirements else None
    env: Envelope = compliance.check_compliance(spec, subs, llm, vendor=vendor, package=package, requirements=reqs)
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
    env = Envelope(
        specialist="spec_requirements",
        result={"spec_doc_id": spec.doc_id, "requirements": [r.model_dump(mode="json") for r in reqs],
                "rejected": rejected},
        sources=[r.source for r in reqs],
        confidence=1.0 if not rejected else round(len(reqs) / (len(reqs) + len(rejected)), 2),
        needs_human=bool(rejected),
        human_review_reasons=rejected,
        meta=compliance._meta(llm, t0, m),
    )
    out = env.model_dump(mode="json")
    out["run_id"] = record("spec_requirements", {"spec": spec_path}, out, llm.usage.since(m).log)
    return out

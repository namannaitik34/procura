"""Spec & submittal compliance specialist.

Pipeline (LLM reads, code verifies):
  1. EXTRACT  - LLM lists every checkable requirement in the spec, quoting it verbatim.
  2. GROUND   - code checks each requirement quote exists in the spec; invented ones are dropped.
  3. EVALUATE - LLM finds the submittal evidence for each requirement, quoting it verbatim.
  4. VERIFY   - code checks every evidence quote, re-checks numeric values with unit
                normalisation, and sets confidence from the strength of the evidence.
  5. DECIDE   - code rolls findings up into an approve / revise recommendation.

The model never sets the final confidence or recommendation; the code does,
from evidence it has verified.
"""

from __future__ import annotations

import time
from typing import Literal, Optional

from pydantic import BaseModel, Field

from ..grounding import ground_source, normalize, verify_quote
from ..ingest import Document
from ..llm import LLM, LLMRefusal
from ..schemas import (
    ComplianceFinding,
    ComplianceReport,
    ComplianceStatus,
    Envelope,
    EvidenceLevel,
    Requirement,
    RunMeta,
    Source,
)
from ..units import compare, parse_quantities

SPECIALIST = "spec_compliance"

# ---------------------------------------------------------------------------
# LLM I/O schemas (internal; kept flat so structured output stays simple)
# ---------------------------------------------------------------------------


class _ExtractedReq(BaseModel):
    section: str = Field(description="Paragraph number exactly as in the spec, e.g. '2.2.C'")
    page: int
    quote: str = Field(description="The requirement copied VERBATIM from the spec (a full sentence or clause)")
    attribute: str
    operator: Literal[">=", "<=", "==", "in", "present", "text"]
    value: Optional[str] = Field(description="Required value with its unit as written, or null")
    critical: bool


class _Extraction(BaseModel):
    requirements: list[_ExtractedReq]


class _Eval(BaseModel):
    req_id: str
    status: Literal["complies", "deviates", "missing", "needs_review"]
    submitted_value: Optional[str] = Field(description="What the submittal states, with unit, or null")
    evidence_doc_id: Optional[str]
    evidence_page: Optional[int]
    evidence_quote: Optional[str] = Field(description="VERBATIM text from the submittal, or null if missing")
    explanation: str


class _Evaluation(BaseModel):
    evaluations: list[_Eval]


EXTRACT_SYSTEM = """You are a senior electrical engineer reviewing a construction specification section (CSI format).
Extract every requirement that a supplier's product submittal can be checked against: ratings, materials, dimensions,
listings/standards, features, accessories, warranty, and documents the submittal itself must contain.

Rules:
- One requirement per distinct checkable constraint. Split sentences that impose several constraints.
- `quote` must be copied character-for-character from the spec. Do not paraphrase. It will be verified by code.
- `section` is the paragraph number (e.g. 2.2.C). `page` is the <page n> it appears on.
- operator: '>=' minimum, '<=' maximum, '==' exact value, 'in' one of a list, 'present' a feature/document must be
  provided, 'text' other qualitative requirement.
- critical = true for anything affecting safety, electrical ratings, code listing, physical fit, or seismic.
- Skip general references, field work done by other trades, and installation-only requirements."""

EVAL_SYSTEM = """You are a senior electrical engineer checking a supplier submittal against specification requirements.
For EACH requirement given, find what the submittal says and classify it:
- complies: the submittal explicitly meets or exceeds it.
- deviates: the submittal explicitly states something that does not meet it (lower rating, different material,
  "available upon request" where the document is required with the submittal, etc.).
- missing: the submittal does not address it at all.
- needs_review: the submittal is ambiguous, conditional, or contradicts itself.

Rules:
- evidence_quote must be copied character-for-character from the submittal; it will be verified by code.
  If you cannot quote supporting text, use status 'missing' or 'needs_review' and evidence_quote null.
- submitted_value: the value as the submittal states it, including the unit.
- Never assume a feature is included because it is common. Absence of evidence is 'missing'.
- Return one evaluation per req_id, in the order given."""


# ---------------------------------------------------------------------------
# Confidence policy (evidence -> confidence). Tuned on Project Alpha, held fixed for eval.
# ---------------------------------------------------------------------------

CONF = {
    EvidenceLevel.EXACT: 0.95,
    EvidenceLevel.NORMALIZED: 0.92,
    EvidenceLevel.TEXTUAL: 0.80,
    EvidenceLevel.INFERRED: 0.35,
    EvidenceLevel.NONE: 0.70,  # "missing": absence is harder to prove than presence
}
HUMAN_THRESHOLD = 0.6


def _value_in_quote(value: str | None, quote: str | None) -> bool:
    """The submitted value must actually appear in the quoted evidence."""
    if not value or not quote:
        return False
    if normalize(value) in normalize(quote):
        return True
    vq = parse_quantities(value)
    qq = parse_quantities(quote)
    return any(abs(a.value - b.value) < 1e-6 and a.dimension == b.dimension for a in vq for b in qq)


def extract_requirements(spec: Document, llm: LLM) -> tuple[list[Requirement], list[str]]:
    out = llm.parse(system=EXTRACT_SYSTEM, user=spec.render(max_chars=400_000), schema=_Extraction,
                    task="extract_requirements")
    reqs: list[Requirement] = []
    rejected: list[str] = []
    counters: dict[str, int] = {}
    for r in out.requirements:
        g = verify_quote(spec, r.quote, r.page)
        if not g.found:
            rejected.append(f"{r.section}: requirement quote not found in spec ({g.reason}); dropped")
            continue
        counters[r.section] = counters.get(r.section, 0) + 1
        reqs.append(Requirement(
            req_id=f"R-{r.section}-{counters[r.section]}",
            section=r.section, text=r.quote, attribute=r.attribute, operator=r.operator,
            value=r.value, critical=r.critical,
            source=Source(doc_id=spec.doc_id, doc_title=spec.title, page=g.page, section=r.section,
                          quote=r.quote, verified=True),
        ))
    return reqs, rejected


def _finalize(req: Requirement, ev: _Eval | None, docs: dict[str, Document]) -> ComplianceFinding:
    if ev is None:
        return ComplianceFinding(
            requirement=req, status=ComplianceStatus.NEEDS_REVIEW, confidence=0.2,
            evidence_level=EvidenceLevel.NONE, needs_human=True,
            explanation="Model returned no evaluation for this requirement.",
        )

    status = ComplianceStatus(ev.status)
    notes = [ev.explanation]
    evidence: list[Source] = []
    verified = False

    if ev.evidence_quote:
        src = Source(doc_id=ev.evidence_doc_id or "", page=ev.evidence_page, quote=ev.evidence_quote)
        src, g = ground_source(src, docs)
        verified = g.found
        evidence.append(src)
        if not g.found:
            notes.append(f"Evidence quote could not be verified ({g.reason}).")
        elif "page corrected" in g.reason:
            notes.append(g.reason)

    # --- evidence level and status reconciliation ---
    if status == ComplianceStatus.MISSING:
        level = EvidenceLevel.NONE
    elif status == ComplianceStatus.NEEDS_REVIEW:
        level = EvidenceLevel.TEXTUAL if verified else EvidenceLevel.INFERRED
    elif not verified:
        # A complies/deviates verdict without verifiable evidence is not trusted.
        level = EvidenceLevel.INFERRED
        notes.append(f"Model said '{status.value}' without verifiable evidence; downgraded to needs_review.")
        status = ComplianceStatus.NEEDS_REVIEW
    else:
        level = EvidenceLevel.TEXTUAL
        # The value-in-quote rule guards numbers (a misread "50 kA" must not slip through). Text values
        # such as "ICC-ES AC156, Ip = 1.5" are often reworded by the model; the verified quote is the evidence.
        if req.operator in {">=", "<=", "=="} and ev.submitted_value and parse_quantities(ev.submitted_value):
            if not _value_in_quote(ev.submitted_value, ev.evidence_quote):
                notes.append(f"Submitted value '{ev.submitted_value}' does not appear in the quoted evidence.")
                level = EvidenceLevel.INFERRED
                status = ComplianceStatus.NEEDS_REVIEW
            else:
                cmp = compare(req.value, req.operator, ev.submitted_value)
                if cmp.ok is None:
                    notes.append(f"Numeric check skipped: {cmp.detail}.")
                else:
                    notes.append(f"Numeric check: {cmp.detail}.")
                    code_status = ComplianceStatus.COMPLIES if cmp.ok else ComplianceStatus.DEVIATES
                    if code_status != status:
                        notes.append(f"Model said '{status.value}' but the unit-normalised check says "
                                     f"'{code_status.value}'; flagged for a human.")
                        status = ComplianceStatus.NEEDS_REVIEW
                        level = EvidenceLevel.INFERRED
                    else:
                        same_text = normalize(req.value or "") in normalize(ev.submitted_value)
                        level = EvidenceLevel.EXACT if same_text else EvidenceLevel.NORMALIZED

    conf = CONF[level]
    if status == ComplianceStatus.NEEDS_REVIEW:
        conf = min(conf, 0.4)
    needs_human = conf < HUMAN_THRESHOLD or (req.critical and status == ComplianceStatus.NEEDS_REVIEW)

    return ComplianceFinding(
        requirement=req, status=status, submitted_value=ev.submitted_value, evidence=evidence,
        evidence_level=level, confidence=round(conf, 2), explanation=" ".join(notes),
        needs_human=needs_human,
    )


def _recommend(findings: list[ComplianceFinding]) -> tuple[str, list[str]]:
    crit_bad = [f.requirement.req_id for f in findings if f.requirement.critical
                and f.status in (ComplianceStatus.DEVIATES, ComplianceStatus.MISSING)]
    any_dev = any(f.status in (ComplianceStatus.DEVIATES, ComplianceStatus.MISSING) for f in findings)
    review = sum(f.status == ComplianceStatus.NEEDS_REVIEW for f in findings)
    if findings and review / len(findings) > 0.3:
        return "needs_review", crit_bad
    if crit_bad:
        return "revise_and_resubmit", crit_bad
    if any_dev or review:
        return "approve_as_noted", crit_bad
    return "approve", crit_bad


def check_compliance(
    spec: Document,
    submittals: list[Document],
    llm: LLM,
    *,
    vendor: str,
    package: str = "",
    requirements: list[Requirement] | None = None,
) -> Envelope:
    """Check one vendor's submittal documents against a spec section.

    Pass `requirements` from an earlier run to reuse them across vendors (saves
    one LLM call per vendor and guarantees every vendor is scored on the same list).
    """
    t0 = time.perf_counter()
    mark = llm.usage.mark()
    docs = {spec.doc_id: spec, **{d.doc_id: d for d in submittals}}
    reasons: list[str] = []

    try:
        rejected: list[str] = []
        if requirements is None:
            requirements, rejected = extract_requirements(spec, llm)
        reasons += rejected

        req_lines = "\n".join(
            f'- req_id={r.req_id} | {r.section} | operator {r.operator} | value {r.value!r} | "{r.text}"'
            for r in requirements
        )
        user = (
            "<requirements>\n" + req_lines + "\n</requirements>\n\n<submittal>\n"
            + "\n".join(d.render(max_chars=400_000) for d in submittals) + "\n</submittal>"
        )
        evals = llm.parse(system=EVAL_SYSTEM, user=user, schema=_Evaluation, task=f"evaluate_{vendor}")
    except LLMRefusal as e:
        return Envelope(specialist=SPECIALIST, result={"error": str(e)}, confidence=0.0, needs_human=True,
                        human_review_reasons=[str(e)], meta=_meta(llm, t0, mark))

    by_id = {e.req_id: e for e in evals.evaluations}
    findings = [_finalize(r, by_id.get(r.req_id), docs) for r in requirements]
    rec, crit_bad = _recommend(findings)

    summary: dict[str, int] = {s.value: 0 for s in ComplianceStatus}
    for f in findings:
        summary[f.status.value] += 1

    report = ComplianceReport(
        package=package or spec.title, vendor=vendor, spec_doc_id=spec.doc_id,
        submittal_doc_ids=[d.doc_id for d in submittals], findings=findings, summary=summary,
        critical_deviations=crit_bad, recommendation=rec,
    )

    for f in findings:
        if f.needs_human:
            reasons.append(f"{f.requirement.req_id} ({f.requirement.attribute}): {f.status.value}, "
                           f"confidence {f.confidence}")
    if rec in ("revise_and_resubmit", "reject"):
        reasons.append(f"Recommendation '{rec}' returns a submittal to the vendor; needs engineer sign-off.")

    sources = [f.requirement.source for f in findings] + [s for f in findings for s in f.evidence]
    conf = sum(f.confidence for f in findings) / len(findings) if findings else 0.0

    return Envelope(
        specialist=SPECIALIST, result=report.model_dump(mode="json"), sources=sources,
        confidence=round(conf, 2), needs_human=bool(reasons), human_review_reasons=reasons,
        meta=_meta(llm, t0, mark),
    )


def _meta(llm: LLM, t0: float, mark=None) -> RunMeta:
    u = llm.usage.since(mark) if mark else llm.usage
    return RunMeta(model=u.model, input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                   cost_usd=u.cost_usd, latency_s=round(time.perf_counter() - t0, 2), llm_calls=u.calls)

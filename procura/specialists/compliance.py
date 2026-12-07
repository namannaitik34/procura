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

import re
import time
from typing import Literal, Optional

from pydantic import BaseModel, Field

from ..checks import check_enclosure, check_window, is_window, option_only
from ..coverage import spec_coverage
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
from ..units import _NUM, _QTY, compare, guess_decimal, parse_quantities, parse_quantity, to_float

LANG_NAMES = {"de": "German", "ru": "Russian", "uk": "Ukrainian", "fr": "French", "es": "Spanish", "it": "Italian",
              "pl": "Polish", "nl": "Dutch", "pt": "Portuguese", "cs": "Czech", "ro": "Romanian", "tr": "Turkish",
              "sv": "Swedish", "da": "Danish", "no": "Norwegian", "fi": "Finnish", "hu": "Hungarian", "el": "Greek",
              "ar": "Arabic", "hi": "Hindi", "zh": "Chinese", "ja": "Japanese", "ko": "Korean"}


def results_language(requirements) -> str | None:
    """The spec's language when it is not English: results are then given in it as well as in English."""
    for r in requirements:
        lang = (r.language or "").lower() if r.origin == "spec" else ""
        if lang:
            return None if lang.startswith("en") else lang
    return None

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
    attribute_local: Optional[str] = Field(default=None, description="The attribute in the spec's own language; "
                                                                     "null if the spec is in English")
    text_en: Optional[str] = Field(default=None, description="Faithful English translation of `quote`; null if the "
                                                             "spec is in English")
    allows_equivalent: bool = Field(default=False, description="True when the spec lets bidders offer an equivalent "
                                    "of the product, brand or catalogue number this requirement names")
    group: Literal["technical", "eligibility"] = Field(default="technical", description="'eligibility' only for "
                                                       "requirements about the bidder itself")


class _Extraction(BaseModel):
    language: str = Field(default="en", description="ISO 639-1 code of the spec's language, e.g. en, de, ru, uk, fr")
    requirements: list[_ExtractedReq]


class _Eval(BaseModel):
    req_id: str
    status: Literal["complies", "deviates", "missing", "needs_review"]
    submitted_value: Optional[str] = Field(description="What the submittal states, with unit, or null")
    evidence_doc_id: Optional[str]
    evidence_page: Optional[int]
    evidence_quote: Optional[str] = Field(description="VERBATIM text from the submittal, or null if missing")
    substitute_offered: bool = Field(default=False, description="True when the seller offers a different product, "
                                     "brand, model or catalogue number than the one the requirement names (an "
                                     "analogue / equivalent), rather than stating a value that fails it")
    explanation: str = Field(description="Why, in English")
    explanation_local: Optional[str] = Field(default=None, description="The same explanation in the language "
                                             "requested in the prompt; null when no other language is requested")


class _Evaluation(BaseModel):
    evaluations: list[_Eval]


EXTRACT_SYSTEM = """You are a senior electrical engineer reviewing a construction specification section (CSI format).
Extract every requirement that a supplier's product submittal can be checked against: ratings, materials, dimensions,
listings/standards, features, accessories, warranty, and documents the submittal itself must contain.

Rules:
- One requirement per distinct checkable constraint. Split sentences that impose several constraints.
- Lists: when a paragraph lists items (standards, features, functions, accessories; numbered 1., 2. or a), b) or
  1), 2)), give EVERY item its own requirement, quoting that item. Never keep only some items of a list. The lead-in
  line ("comply with the following standards:") is not a requirement on its own.
- Choices are not lists to split: when the paragraph lets the supplier pick ONE of the items ("produced by one of
  the following", "any of", "either ... or", a list of acceptable manufacturers or options), give ONE requirement with
  operator 'in', the lead-in line as the quote, and every item in `value` (e.g. "Cutler-Hammer; General Electric;
  Square D; Siemens"). Meeting any one item meets it.
- `quote` must be copied character-for-character from the spec. Do not paraphrase. It will be verified by code.
- `section` is the paragraph number (e.g. 2.2.C). `page` is the <page n> it appears on.
- operator: '>=' minimum, '<=' maximum, '==' exact value, 'in' one of a list, 'present' a feature/document must be
  provided, 'text' other qualitative requirement.
- critical = true for anything affecting safety, electrical ratings, code listing, physical fit, or seismic.
- Skip general references, field work done by other trades, and installation-only requirements.
- allows_equivalent = true when the spec lets bidders offer an equivalent of the product, brand, model or catalogue
  number the requirement names: "or equivalent", "or equal", "oder gleichwertig", "или эквивалент", "або еквівалент",
  "аналог". When the spec states this as a GENERAL rule (e.g. "the words 'or equivalent' apply"), set it on every
  requirement that names a product, brand, model or catalogue number.

Language: the spec may be written in any language (German, Russian, Ukrainian, French, Spanish, Polish...).
- `quote` stays in the ORIGINAL language, character for character. Never translate a quote.
- `value` exactly as written (keep the original decimal comma, units and spacing).
- `attribute` is a short English name. When the spec is not in English, also give `attribute_local` (the same name in
  the spec's language) and `text_en` (a faithful English translation of the quote); otherwise leave both null.
- `language`: the ISO 639-1 code of the spec's language."""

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
- A feature offered as an option ("available", "optional", "upon request") is not standard: 'needs_review'.
- A requirement that must hold "over the full range" (of loads, voltages) is met only if the submittal states it
  for the whole range; a value stated for part of the range is 'needs_review'.
- An operating range the equipment must accept (input voltage or frequency range) is met by a WIDER range; a limit
  it must stay within (regulation, distortion) is met by a NARROWER one.
- Copy evidence_quote exactly as the submittal's text reads, even when words run together without spaces.
- Return one evaluation per req_id, in the order given.
- substitute_offered = true when the seller offers a different product, brand, model or catalogue number than the
  one named (an analogue or equivalent), as opposed to stating a value that fails the requirement.

Language: the submittal may be in any language, and not necessarily the spec's.
- `evidence_quote` stays in the submittal's ORIGINAL language, character for character. Never translate it.
- `submitted_value` exactly as written (keep the decimal comma and units).
- `explanation` is always in English. If the prompt asks for another results language, also write the same
  explanation in that language in `explanation_local`; otherwise leave it null."""


# ---------------------------------------------------------------------------
# Confidence policy (evidence -> confidence). Tuned on Project Alpha, held fixed for eval.
# ---------------------------------------------------------------------------

# How often a finding at each evidence level turned out right against the hand labels (eval/calibration.py): fitted
# on the development runs only, each labelled set weighted equally and shrunk toward the earlier values, then checked
# on held-out runs (calibration error 20 -> 6 points). Every value stays on the same side of HUMAN_THRESHOLD as
# before, so the same findings go to a person. Before calibration: 0.95 / 0.92 / 0.80 / 0.35 / 0.70.
CONF = {
    EvidenceLevel.EXACT: 0.98,
    EvidenceLevel.NORMALIZED: 0.98,
    EvidenceLevel.TEXTUAL: 0.96,
    EvidenceLevel.INFERRED: 0.35,
    EvidenceLevel.NONE: 0.81,  # "missing": absence is harder to prove than presence (47.7% right on one real set)
}
HUMAN_THRESHOLD = 0.6
EVAL_BATCH = 60  # requirements per evaluation call


def _value_in_quote(value: str | None, quote: str | None, decimal: str | None = None) -> bool:
    """The submitted value must actually appear in the quoted evidence."""
    if not value or not quote:
        return False
    if normalize(value) in normalize(quote):
        return True
    vq = parse_quantities(value, decimal)
    qq = parse_quantities(quote, decimal)
    if any(abs(a.value - b.value) < 1e-6 and a.dimension == b.dimension for a in vq for b in qq):
        return True
    return bool(vq) and _table_value(vq[0], value, quote, decimal)


_QUOTE_NUM = re.compile(rf"(?<![\w.,])(?:{_NUM})(?![\w]|[.,]\d)")
_UNIT_WORD = re.compile(r"[^\W\d_]+(?:/[^\W\d_]+)?")


def _table_value(q, value: str, quote: str, decimal: str | None) -> bool:
    """A spec-sheet table prints the unit in the row or column header and the number on its own:
    'Piston Speed ft/min (m/min) 2,126 (648)', 'Volts (DC) 24'. The value's number must stand alone in the quote
    (not attached to some other unit: '100 kA' never matches '100 A'), and the quote must name a unit of the same
    kind (a header word such as 'Volts' or 'ft/min')."""
    m = re.search(_NUM, value)
    if not m:
        return False
    try:
        want = to_float(m.group(0), decimal)
    except ValueError:
        return False
    bare = False
    for n in _QUOTE_NUM.finditer(quote):
        try:
            if abs(to_float(n.group(0), decimal) - want) > 1e-9:
                continue
        except ValueError:
            continue
        if _QTY.match(quote, n.start()):
            continue  # this number carries its own (different) unit
        bare = True
        break
    if not bare:
        return False
    return any((u := parse_quantity("1 " + w)) and u.dimension == q.dimension for w in _UNIT_WORD.findall(quote))


ELIGIBILITY_ADDON = """

Also extract BIDDER ELIGIBILITY requirements, with group = 'eligibility': documents and statements about the bidder
itself that the bid must contain, such as registration or licence documents, qualification and experience (similar
contracts), financial standing, tax certificates, signed declarations or confirmation statements, sanctions and
country-of-origin statements, authorised signatory. Use operator 'present' for a document that must be provided.
Every other requirement has group = 'technical'."""
TECHNICAL_ONLY = """

Set group = 'technical' on every requirement; bidder eligibility documents are out of scope for this run."""


def extract_requirements(spec: Document, llm: LLM,
                         include_eligibility: bool = False) -> tuple[list[Requirement], list[str]]:
    system = EXTRACT_SYSTEM + (ELIGIBILITY_ADDON if include_eligibility else TECHNICAL_ONLY)
    out = llm.parse(system=system, user=spec.render(max_chars=400_000), schema=_Extraction,
                    task="extract_requirements")
    lang = (out.language or "en").lower()[:5]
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
            value=r.value, critical=r.critical, language=lang,
            attribute_local=r.attribute_local if lang != "en" else None,
            text_en=r.text_en if lang != "en" else None,
            allows_equivalent=r.allows_equivalent,
            group=r.group if include_eligibility else "technical",
            source=Source(doc_id=spec.doc_id, doc_title=spec.title, page=g.page, section=r.section,
                          quote=r.quote, verified=True),
        ))
    return reqs, rejected


def _finalize(req: Requirement, ev: _Eval | None, docs: dict[str, Document],
              dec_spec: str | None = None, dec_sub: str | None = None) -> ComplianceFinding:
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
        req_full = f"{req.text} {req.value or ''}"
        window = is_window(req_full, req.attribute or "")
        code_ok, detail = (check_window(req_full, req.attribute or "", ev.submitted_value) if window
                           else check_enclosure(req_full, ev.submitted_value, ev.evidence_quote))
        if status == ComplianceStatus.COMPLIES and req.operator in {"present", "text", "in"} and \
                option_only(req.text, ev.evidence_quote):
            # "Wall brackets available for units up to 75 kVA": an option, not a standard feature (blind transformer
            # run, 2026-12-07)
            notes.append("The evidence offers this as an option ('available', 'optional'), not as standard; a person "
                         "must confirm it is included.")
            status = ComplianceStatus.NEEDS_REVIEW
        elif code_ok is not None:
            notes.append(f"Code check: {detail}.")
            code_status = ComplianceStatus.COMPLIES if code_ok else ComplianceStatus.DEVIATES
            if code_status != status:
                notes.append(f"Model said '{status.value}' but the code check says '{code_status.value}'; "
                             "flagged for a human.")
                status = ComplianceStatus.NEEDS_REVIEW
                level = EvidenceLevel.INFERRED
            else:
                level = EvidenceLevel.NORMALIZED
        elif window and status == ComplianceStatus.DEVIATES:
            # a window code cannot line up (a percent against volts with no nominal): a wider window is not a
            # deviation, so a "deviates" here is not trusted
            notes.append(f"A tolerance window the code could not compare ({detail or 'units differ'}); a wider "
                         "window than required meets it, so a person must confirm the deviation.")
            status = ComplianceStatus.NEEDS_REVIEW
        # The value-in-quote rule guards numbers (a misread "50 kA" must not slip through). Text values
        # such as "ICC-ES AC156, Ip = 1.5" are often reworded by the model; the verified quote is the evidence.
        elif req.operator in {">=", "<=", "=="} and ev.submitted_value and parse_quantities(ev.submitted_value, dec_sub):
            if not _value_in_quote(ev.submitted_value, ev.evidence_quote, dec_sub):
                notes.append(f"Submitted value '{ev.submitted_value}' does not appear in the quoted evidence.")
                level = EvidenceLevel.INFERRED
                status = ComplianceStatus.NEEDS_REVIEW
            else:
                dec_req = guess_decimal(req.value) or (dec_spec if req.origin == "spec" else None)
                cmp = compare(req.value, req.operator, ev.submitted_value,
                              decimal_required=dec_req, decimal_submitted=dec_sub)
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

    # "Or equivalent": a substitute product is not a deviation by itself when the spec allows equivalents. Decided by
    # code, so every seller is treated the same way (the model's verdict on this varied between sellers).
    if req.allows_equivalent and ev.substitute_offered and status == ComplianceStatus.DEVIATES:
        status = ComplianceStatus.NEEDS_REVIEW
        level = EvidenceLevel.TEXTUAL if verified else EvidenceLevel.INFERRED
        notes.append("An equivalent product is offered and the spec allows equivalents ('or equivalent'), so this "
                     "is not counted as a deviation; a person must confirm the equivalence.")

    conf = CONF[level]
    if status == ComplianceStatus.NEEDS_REVIEW:
        conf = min(conf, 0.4)
    needs_human = conf < HUMAN_THRESHOLD or (req.critical and status == ComplianceStatus.NEEDS_REVIEW)

    return ComplianceFinding(
        requirement=req, status=status, submitted_value=ev.submitted_value, evidence=evidence,
        evidence_level=level, confidence=round(conf, 2), explanation=" ".join(notes),
        explanation_local=ev.explanation_local or None, needs_human=needs_human,
    )


def _recommend(findings: list[ComplianceFinding]) -> tuple[str, list[str]]:
    return recommend_from([(f.status.value, f.requirement.critical, f.requirement.req_id) for f in findings])


def recommend_from(items: list[tuple[str, bool, str]]) -> tuple[str, list[str]]:
    """(status, critical, req_id) for each finding -> (recommendation, critical req_ids that deviate or are missing).
    Shared with procura.reviews, which recomputes it from a person's final statuses."""
    bad = {ComplianceStatus.DEVIATES.value, ComplianceStatus.MISSING.value}
    crit_bad = [rid for st, crit, rid in items if crit and st in bad]
    any_dev = any(st in bad for st, _, _ in items)
    review = sum(st == ComplianceStatus.NEEDS_REVIEW.value for st, _, _ in items)
    if items and review / len(items) > 0.3:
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
    include_eligibility: bool = False,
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
        coverage = None
        if requirements is None:
            requirements, rejected = extract_requirements(spec, llm, include_eligibility)
            coverage = spec_coverage(spec, requirements)
            if coverage["uncovered"]:
                rejected.append(f"Spec coverage: {coverage['statement']}")
        reasons += rejected

        local = results_language(requirements)
        ask = (f"Results language: also write each explanation in {LANG_NAMES.get(local, local)} "
               f"(explanation_local).\n\n" if local else "Results language: English only.\n\n")
        submittal = "\n".join(d.render(max_chars=400_000) for d in submittals)
        # A long spec gives hundreds of requirements; checking them in batches keeps each answer well inside the
        # model's output limit. Every batch sees the whole submittal.
        evaluations: list[_Eval] = []
        batches = [requirements[i:i + EVAL_BATCH] for i in range(0, len(requirements), EVAL_BATCH)]
        for n, batch in enumerate(batches, 1):
            req_lines = "\n".join(
                f'- req_id={r.req_id} | {r.section} | operator {r.operator} | value {r.value!r}'
                f'{" | equivalents allowed" if r.allows_equivalent else ""} | "{r.text}"'
                for r in batch
            )
            user = (ask + "<requirements>\n" + req_lines + "\n</requirements>\n\n<submittal>\n" + submittal
                    + "\n</submittal>")
            task = f"evaluate_{vendor}" + (f"_part{n}" if len(batches) > 1 else "")
            evaluations += llm.parse(system=EVAL_SYSTEM, user=user, schema=_Evaluation, task=task).evaluations
        evals = _Evaluation(evaluations=evaluations)
    except LLMRefusal as e:
        return Envelope(specialist=SPECIALIST, result={"error": str(e)}, confidence=0.0, needs_human=True,
                        human_review_reasons=[str(e)], meta=_meta(llm, t0, mark))

    by_id = {e.req_id: e for e in evals.evaluations}
    dec_spec = guess_decimal(" ".join(spec.pages))
    dec_sub = guess_decimal(" ".join(p for d in submittals for p in d.pages))
    findings = [_finalize(r, by_id.get(r.req_id), docs, dec_spec, dec_sub) for r in requirements]
    rec, crit_bad = _recommend(findings)

    summary: dict[str, int] = {s.value: 0 for s in ComplianceStatus}
    for f in findings:
        summary[f.status.value] += 1

    report = ComplianceReport(
        package=package or spec.title, vendor=vendor, spec_doc_id=spec.doc_id,
        submittal_doc_ids=[d.doc_id for d in submittals], findings=findings, summary=summary,
        critical_deviations=crit_bad, recommendation=rec, language=results_language(requirements),
        coverage=coverage,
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


# ---------------------------------------------------------------------------
# Buyer-added requirements: checks the buyer types in, beyond the spec document
# ---------------------------------------------------------------------------

BUYER_DOC_ID = "buyer_requirements"


def buyer_requirement(n: int, *, attribute: str, text: str, operator: str, value: str | None,
                      critical: bool, added_at: str) -> Requirement:
    """A requirement the buyer typed in. It has no spec page to cite, so its source says who added it and when;
    the seller's side is still quoted and verified exactly like a spec requirement."""
    section = f"Buyer {n}"
    return Requirement(
        req_id=f"B-{n}", section=section, text=text, attribute=attribute, operator=operator,
        value=value or None, critical=critical, origin="buyer", added_at=added_at,
        source=Source(doc_id=BUYER_DOC_ID, doc_title="Added by the buyer", section=section, quote=text,
                      verified=True),
    )


def rebuild(env: dict, findings: list[ComplianceFinding]) -> dict:
    """Recompute summary, recommendation, confidence and hand-off reasons of a compliance Envelope (as JSON)
    after its findings changed. Keeps everything else (requirements_used, run_id, meta)."""
    out = dict(env)
    res = dict(env["result"])
    rec, crit_bad = _recommend(findings)
    summary: dict[str, int] = {s.value: 0 for s in ComplianceStatus}
    for f in findings:
        summary[f.status.value] += 1
    res.update(findings=[f.model_dump(mode="json") for f in findings], summary=summary,
               critical_deviations=crit_bad, recommendation=rec)
    reasons = [r for r in env.get("human_review_reasons", []) if "requirement quote not found" in r]
    reasons += [f"{f.requirement.req_id} ({f.requirement.attribute}): {f.status.value}, confidence {f.confidence}"
                for f in findings if f.needs_human]
    if rec in ("revise_and_resubmit", "reject"):
        reasons.append(f"Recommendation '{rec}' returns a submittal to the vendor; needs engineer sign-off.")
    out.update(result=res, human_review_reasons=reasons, needs_human=bool(reasons),
               sources=[f.requirement.source.model_dump(mode="json") for f in findings]
               + [s.model_dump(mode="json") for f in findings for s in f.evidence],
               confidence=round(sum(f.confidence for f in findings) / len(findings), 2) if findings else 0.0)
    return out


def merge_findings(env: dict, extra: dict) -> dict:
    """Add the findings of a smaller run (e.g. only the new buyer requirements) into an existing Envelope.
    A finding for the same req_id is replaced. Tokens, cost, time and calls are added up."""
    old = [ComplianceFinding.model_validate(f) for f in env["result"]["findings"]]
    new = [ComplianceFinding.model_validate(f) for f in extra["result"]["findings"]]
    ids = {f.requirement.req_id for f in new}
    out = rebuild(env, [f for f in old if f.requirement.req_id not in ids] + new)
    meta = dict(env.get("meta", {}))
    for k in ("input_tokens", "output_tokens", "llm_calls"):
        meta[k] = int(meta.get(k, 0) or 0) + int(extra.get("meta", {}).get(k, 0) or 0)
    for k in ("cost_usd", "latency_s"):
        meta[k] = round(float(meta.get(k, 0) or 0) + float(extra.get("meta", {}).get(k, 0) or 0), 4)
    out["meta"] = meta
    return out


def drop_findings(env: dict, req_ids: set[str]) -> dict:
    """Remove findings (e.g. a buyer requirement that was deleted) and recompute the Envelope."""
    keep = [ComplianceFinding.model_validate(f) for f in env["result"]["findings"]
            if f["requirement"]["req_id"] not in req_ids]
    return rebuild(env, keep)


def _meta(llm: LLM, t0: float, mark=None) -> RunMeta:
    u = llm.usage.since(mark) if mark else llm.usage
    return RunMeta(model=u.model, input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                   cost_usd=u.cost_usd, latency_s=round(time.perf_counter() - t0, 2), llm_calls=u.calls)

"""Vendor pre-qualification specialist: can this seller be awarded at all?

Checks a seller's company papers (licence, insurance certificate, bonding letter, safety record, questionnaire,
declarations) against the buyer's pre-qualification criteria.

Pipeline (model reads, code verifies):
  1. READ    - the model finds, for each criterion, every statement in the seller's papers that answers it,
               quoting each one verbatim (a figure can appear in more than one document).
  2. GROUND  - code checks every quote exists in the documents; an unverifiable statement is not used.
  3. CHECK   - code compares amounts, numbers and durations with the required value, and expiry dates with the
               date the cover must last. It also compares the statements with each other: two documents that give
               different figures for the same thing (a questionnaire EMR of 0.86, a carrier letter of 1.24) are
               sent to a person, whatever the model concluded.
  4. DECIDE  - code rolls the findings up into prequalified / conditional / not_prequalified / needs_review and
               drafts the list of documents to request from the seller (a person approves before it is sent).

With a bid-leveling result it also checks the seller's bonding capacity against its own leveled bid, and says
whether the recommended award can stand.
"""

from __future__ import annotations

import json
import re
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field

from ..grounding import ground_source, normalize
from ..ingest import Document
from ..llm import LLM, LLMRefusal
from ..schemas import (
    Envelope,
    EvidenceLevel,
    PrequalCriterion,
    PrequalFinding,
    PrequalReport,
    PrequalStatus,
    RunMeta,
    Source,
)
from ..units import compare, parse_money, parse_quantity

SPECIALIST = "vendor_prequalification"
CRITERIA_DOC_ID = "prequal_criteria"

# ---------------------------------------------------------------------------
# Criteria
# ---------------------------------------------------------------------------


def load_criteria(path: str | Path) -> tuple[dict, list[PrequalCriterion]]:
    """Criteria JSON: {"name": ..., "items": [PrequalCriterion fields...]}. Each criterion cites the file."""
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    out = []
    for i, c in enumerate(data["items"], 1):
        c = dict(c)
        c.setdefault("source", {"doc_id": path.stem, "doc_title": data.get("name", path.name), "section": c["crit_id"],
                                "quote": c["text"], "verified": True})
        out.append(PrequalCriterion.model_validate(c))
    return data, out


def required_through(as_of: date, explicit: str | None) -> date:
    """Insurance must stay in force through this date: the project's own date, else a year after as_of."""
    return date.fromisoformat(explicit) if explicit else as_of + timedelta(days=365)


# ---------------------------------------------------------------------------
# Model I/O (internal)
# ---------------------------------------------------------------------------


class _Statement(BaseModel):
    value: Optional[str] = Field(description="The figure or fact as written (amount with currency, number, years, "
                                             "or a short phrase), or null")
    expiry_date: Optional[str] = Field(default=None, description="For certificates and licences: the date it "
                                       "expires, as ISO YYYY-MM-DD, only if the quote states it")
    doc_id: str
    page: int
    quote: str = Field(description="VERBATIM text from the document that states it")


class _Answer(BaseModel):
    crit_id: str
    status: Literal["meets", "fails", "missing", "needs_review"]
    statements: list[_Statement] = Field(description="Every statement that answers the criterion, from every "
                                                     "document; empty when nothing answers it")
    explanation: str


class _Reading(BaseModel):
    answers: list[_Answer]


READ_SYSTEM = """You are a procurement officer pre-qualifying a supplier before a contract award.
You get the buyer's pre-qualification criteria and the supplier's company documents (questionnaire, insurance
certificate, bonding letter, safety record, licences, declarations). For EACH criterion:

- statements: every place in the documents that answers it. If the same figure is given in two documents (for example
  the experience modification rate in the questionnaire AND in the insurance carrier's letter), list BOTH, even when
  they agree, and especially when they do not.
- quote: copied character-for-character from the document; it will be verified by code. Never paraphrase.
- value: the figure as written, with its currency or unit (e.g. "$2,000,000", "0.86", "12 years", "4 projects").
- expiry_date: for a certificate, policy or licence, the expiry date in ISO form, only when the quote states it.
- status: meets / fails / missing (not addressed anywhere) / needs_review (ambiguous, conditional, or documents
  disagree). Absence of evidence is 'missing'. Never assume.
- Return one answer per crit_id, in the order given. Explanation in English, one or two sentences."""


# ---------------------------------------------------------------------------
# Deterministic checks
# ---------------------------------------------------------------------------

CONF = {EvidenceLevel.EXACT: 0.95, EvidenceLevel.NORMALIZED: 0.92, EvidenceLevel.TEXTUAL: 0.80,
        EvidenceLevel.INFERRED: 0.35, EvidenceLevel.NONE: 0.70}
HUMAN_THRESHOLD = 0.6
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"], 1)}


def dates_in(text: str) -> list[date]:
    """Dates written in a quote: 2027-03-31, 03/31/2027 (US order), 31.03.2027, March 31, 2027, 31 March 2027."""
    out: list[date] = []

    def add(y, m, d):
        try:
            out.append(date(int(y), int(m), int(d)))
        except ValueError:
            pass

    for y, m, d in re.findall(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", text):
        add(y, m, d)
    for m, d, y in re.findall(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", text):
        add(y, m, d)
    for d, m, y in re.findall(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b", text):
        add(y, m, d)
    for mon, d, y in re.findall(r"\b([A-Za-z]{3,9})\.? (\d{1,2}),? (\d{4})\b", text):
        if mon[:3].lower() in _MONTHS:
            add(y, _MONTHS[mon[:3].lower()], d)
    for d, mon, y in re.findall(r"\b(\d{1,2}) ([A-Za-z]{3,9})\.?,? (\d{4})\b", text):
        if mon[:3].lower() in _MONTHS:
            add(y, _MONTHS[mon[:3].lower()], d)
    return out


def _number(text: str | None) -> float | None:
    """First number in a value: '0.86', '1,24' (decimal comma), '12,500' (thousands)."""
    t = text or ""
    t = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", t)
    m = re.search(r"-?\d+(?:[.,]\d+)?", t)
    return float(m.group(0).replace(",", ".")) if m else None


def _amount(text: str | None) -> float | None:
    """Money in a value: '$2,000,000', 'USD 1.5 million', '$1.5M'. Bare numbers count too (criteria files)."""
    if not text:
        return None
    v = parse_money(text)
    if v is not None:
        return v
    n = _number(text)
    if n is None:
        return None
    t = text.lower()
    return n * (1e6 if re.search(r"\d\s*(m\b|million)", t) else 1e3 if re.search(r"\d\s*(k\b|thousand)", t) else 1)


def _value_of(kind: str, text: str | None) -> float | None:
    return _amount(text) if kind == "money" else _number(text)


def _value_in_quote(kind: str, value: str | None, quote: str) -> bool:
    if not value:
        return False
    if normalize(value) in normalize(quote):
        return True
    v = _value_of(kind, value)
    if v is None:
        return False
    if kind == "money":
        return any(abs(v - q) < 0.5 for q in [_amount(m) for m in re.findall(
            r"(?:[$€£]|usd|eur|gbp)?\s?\d[\d,.]*\s?(?:million|m\b|k\b)?", quote, flags=re.I)] if q is not None)
    return any(abs(v - float(x.replace(",", "."))) < 1e-9 for x in re.findall(r"\d+(?:[.,]\d+)?", quote))


def _check(kind: str, op: str, required: str | None, stated: str | None) -> tuple[bool | None, str]:
    """Code's own verdict on a stated value: True pass, False fail, None cannot tell."""
    if kind == "duration":
        c = compare(required, op, stated)
        return c.ok, c.detail
    r, s = _value_of(kind, required), _value_of(kind, stated)
    if r is None or s is None:
        return None, "value could not be read as a number"
    ok = s >= r - 1e-9 if op == ">=" else s <= r + 1e-9 if op == "<=" else abs(s - r) < 1e-9
    fmt = (lambda x: f"{x:,.0f}") if kind == "money" else (lambda x: f"{x:g}")
    return ok, f"stated {fmt(s)} {op} required {fmt(r)} -> {'pass' if ok else 'fail'}"


def _resolve(c: PrequalCriterion, bid_total: float | None, through: date) -> tuple[str | None, str | None]:
    """(value to check against, reason it cannot be checked)."""
    v = c.value
    if v and "{bid_total}" in v:
        if bid_total is None:
            return None, "No leveled bid amount for this seller, so bonding capacity cannot be compared with it."
        return f"{bid_total:,.2f}", None
    if v and "{required_through}" in v:
        return through.isoformat(), None
    return v, None


def _finalize(c: PrequalCriterion, ans: _Answer | None, docs: dict[str, Document], as_of: date, through: date,
              bid_total: float | None) -> PrequalFinding:
    required, unresolved = _resolve(c, bid_total, through)
    if ans is None:
        return PrequalFinding(criterion=c, status=PrequalStatus.NEEDS_REVIEW, required_value=required,
                              confidence=0.2, needs_human=True, explanation="The model returned no answer for this "
                              "criterion.")
    notes = [ans.explanation] if len(ans.explanation.strip(" .")) > 1 else []
    good: list[tuple[_Statement, Source]] = []
    evidence: list[Source] = []
    for st in ans.statements:
        src, g = ground_source(Source(doc_id=st.doc_id, page=st.page, quote=st.quote), docs)
        evidence.append(src)
        if not g.found:
            notes.append(f"A quoted statement could not be found in {st.doc_id} ({g.reason}) and was not used.")
            continue
        if c.kind in ("money", "number") and st.value and not _value_in_quote(c.kind, st.value, st.quote):
            notes.append(f"Stated value '{st.value}' does not appear in its quote and was not used.")
            continue
        if c.kind == "date" and st.expiry_date:
            try:
                exp = date.fromisoformat(st.expiry_date)
            except ValueError:
                exp = None
            if exp is None or exp not in dates_in(st.quote):
                notes.append(f"Expiry date '{st.expiry_date}' is not written in its quote and was not used.")
                continue
        good.append((st, src))

    status = PrequalStatus(ans.status)
    level = EvidenceLevel.TEXTUAL if good else EvidenceLevel.NONE
    stated = good[0][0].value if good else None

    if not good:
        if status in (PrequalStatus.MEETS, PrequalStatus.FAILS):
            notes.append(f"The model said '{status.value}' without a verifiable statement; treated as missing.")
            level = EvidenceLevel.INFERRED
        status = PrequalStatus.MISSING if status != PrequalStatus.NEEDS_REVIEW else status
    elif c.kind in ("money", "number", "duration"):
        vals = {}
        for st, src in good:
            v = (compare("0 days", ">=", st.value).ok is not None and st.value) if c.kind == "duration" else \
                _value_of(c.kind, st.value)
            if v not in (None, False):
                vals.setdefault(v, []).append(f"{st.value} ({src.doc_id} p.{src.page})")
        if len(vals) > 1:
            status, level = PrequalStatus.NEEDS_REVIEW, EvidenceLevel.TEXTUAL
            stated = " vs ".join(x[0].split(" (")[0] for x in vals.values())
            notes.append("The documents disagree: " + " vs ".join(x[0] for x in vals.values())
                         + ". A person must find out which is right.")
            worst = [_check(c.kind, c.operator, required, st.value)[0] for st, _ in good] if required else []
            if False in worst:
                notes.append("At least one of the stated figures fails the criterion.")
        elif unresolved:
            status, level = PrequalStatus.NEEDS_REVIEW, EvidenceLevel.TEXTUAL
            notes.append(unresolved)
        elif required and c.operator in (">=", "<=", "=="):
            ok, detail = _check(c.kind, c.operator, required, stated)
            if ok is None:
                notes.append(f"Check skipped: {detail}.")
            else:
                notes.append(f"Check: {detail}.")
                code = PrequalStatus.MEETS if ok else PrequalStatus.FAILS
                if status not in (code, PrequalStatus.NEEDS_REVIEW):
                    notes.append(f"The model said '{status.value}' but the code's check says '{code.value}'; "
                                 "the code's result is used.")
                status = code
                level = EvidenceLevel.EXACT if normalize(required) in normalize(stated or "") else \
                    EvidenceLevel.NORMALIZED
    elif c.kind == "date":
        exps = sorted({date.fromisoformat(st.expiry_date) for st, _ in good if st.expiry_date})
        if not exps:
            status, level = PrequalStatus.NEEDS_REVIEW, EvidenceLevel.TEXTUAL
            notes.append("No expiry date is stated, so the code cannot confirm the cover lasts long enough.")
        else:
            first = exps[0]
            stated = first.isoformat()
            if first < as_of:
                status = PrequalStatus.EXPIRES_EARLY
                notes.append(f"Check: expired on {first.isoformat()}, before {as_of.isoformat()} (today).")
            elif required and first < date.fromisoformat(required):
                status = PrequalStatus.EXPIRES_EARLY
                notes.append(f"Check: expires {first.isoformat()}, before it must stay in force "
                             f"({required}). A renewed certificate is needed before award.")
            else:
                status = PrequalStatus.MEETS
                notes.append(f"Check: in force until {first.isoformat()}"
                             + (f", covering {required}." if required else "."))
            level = EvidenceLevel.EXACT
    elif c.kind == "present" and status == PrequalStatus.MISSING:
        # a verified statement exists: the model's 'missing' is contradicted by its own evidence
        status = PrequalStatus.NEEDS_REVIEW

    conf = CONF[level]
    if status == PrequalStatus.NEEDS_REVIEW:
        conf = min(conf, 0.4)
    needs_human = conf < HUMAN_THRESHOLD or (c.critical and status != PrequalStatus.MEETS)
    return PrequalFinding(criterion=c, status=status, stated_value=stated, required_value=required,
                          evidence=evidence, evidence_level=level, confidence=round(conf, 2),
                          explanation=" ".join(notes), needs_human=needs_human)


def _decide(findings: list[PrequalFinding]) -> tuple[str, list[str]]:
    def names(fs):
        return ", ".join(f.criterion.text for f in fs)

    crit = [f for f in findings if f.criterion.critical]
    fails = [f for f in crit if f.status == PrequalStatus.FAILS]
    review = [f for f in crit if f.status == PrequalStatus.NEEDS_REVIEW]
    gaps = [f for f in crit if f.status in (PrequalStatus.MISSING, PrequalStatus.EXPIRES_EARLY)]
    minor = [f for f in findings if not f.criterion.critical and f.status != PrequalStatus.MEETS]
    reasons = []
    if fails:
        reasons.append(f"Fails {len(fails)} required criteria: {names(fails)}.")
    if review:
        reasons.append(f"A person must resolve: {names(review)}.")
    if gaps:
        reasons.append(f"Missing, or lapses too soon: {names(gaps)}.")
    if minor:
        reasons.append(f"Minor (not required for award): {names(minor)}.")
    if fails:
        return "not_prequalified", reasons
    if review:
        return "needs_review", reasons
    if gaps:
        return "conditional", reasons
    return "prequalified", reasons or ["Every required criterion is met, each backed by a verified quote."]


def _requests(findings: list[PrequalFinding], vendor: str) -> list[str]:
    out = []
    for f in findings:
        c = f.criterion
        if f.status == PrequalStatus.EXPIRES_EARLY:
            out.append(f"{vendor}: send a renewed certificate for '{c.text}' in force through {f.required_value} "
                       f"(the current one runs to {f.stated_value}).")
        elif f.status == PrequalStatus.MISSING:
            out.append(f"{vendor}: provide evidence of '{c.text}'"
                       + (f" (required: {c.operator} {f.required_value})." if f.required_value and
                          c.operator in (">=", "<=", "==") else "."))
        elif f.status == PrequalStatus.NEEDS_REVIEW and (m := re.search(r"documents disagree: (.*?)\. A person",
                                                                         f.explanation)):
            out.append(f"{vendor}: explain the conflicting figures for '{c.text}' ({m.group(1)}) and send the "
                       "source document.")
    return out


def _bid_total(leveling: dict | None, vendor_id: str) -> float | None:
    for v in ((leveling or {}).get("result") or {}).get("vendors", []):
        if v.get("vendor_id") == vendor_id:
            return v.get("adjusted_total_usd") or v.get("base_bid_usd")
    return None


def prequalify(
    docs: list[Document],
    criteria: list[PrequalCriterion],
    llm: LLM,
    *,
    vendor_id: str,
    vendor: str,
    as_of: date,
    required_through_date: str | None = None,
    leveling: dict | None = None,
) -> Envelope:
    t0 = time.perf_counter()
    mark = llm.usage.mark()
    by_id = {d.doc_id: d for d in docs}
    through = required_through(as_of, required_through_date)
    bid_total = _bid_total(leveling, vendor_id)
    lines = []
    for c in criteria:
        req, _ = _resolve(c, bid_total, through)
        lines.append(f"- crit_id={c.crit_id} | {c.category} | {c.text}"
                     + (f" | required {c.operator} {req}" if req and c.operator in (">=", "<=", "==") else "")
                     + (" | needs the expiry date" if c.kind == "date" else ""))
    user = (f"Today is {as_of.isoformat()}.\n\n<criteria>\n" + "\n".join(lines) + "\n</criteria>\n\n<documents>\n"
            + "\n".join(d.render(max_chars=300_000) for d in docs) + "\n</documents>")
    try:
        reading = llm.parse(system=READ_SYSTEM, user=user, schema=_Reading, task=f"prequalify_{vendor_id}")
    except LLMRefusal as e:
        return Envelope(specialist=SPECIALIST, result={"error": str(e)}, confidence=0.0, needs_human=True,
                        human_review_reasons=[str(e)], meta=_meta(llm, t0, mark))

    answers = {a.crit_id: a for a in reading.answers}
    findings = [_finalize(c, answers.get(c.crit_id), by_id, as_of, through, bid_total) for c in criteria]
    decision, why = _decide(findings)
    summary = {s.value: 0 for s in PrequalStatus}
    for f in findings:
        summary[f.status.value] += 1

    award_check = None
    reasons = [f"{f.criterion.crit_id} ({f.criterion.text}): {f.status.value}, confidence {f.confidence}"
               for f in findings if f.needs_human]
    rec = ((leveling or {}).get("result") or {}).get("recommended_vendor_id")
    if leveling is not None and rec == vendor_id:
        if decision == "prequalified":
            award_check = f"The recommended award to {vendor} can stand: the seller is pre-qualified."
        else:
            award_check = (f"The recommended award to {vendor} cannot be made yet: pre-qualification is "
                           f"{decision.replace('_', ' ')}. {why[0]}")
            reasons.insert(0, award_check)
    if decision != "prequalified":
        reasons.append(f"Decision '{decision}' affects who can be awarded; a person signs it off.")

    report = PrequalReport(
        vendor_id=vendor_id, vendor=vendor, as_of=as_of.isoformat(), required_through=through.isoformat(),
        bid_total_usd=bid_total, findings=findings, summary=summary, decision=decision, decision_reasons=why,
        document_requests=_requests(findings, vendor), award_check=award_check,
    )
    sources = [f.criterion.source for f in findings if f.criterion.source] + [s for f in findings for s in f.evidence]
    conf = sum(f.confidence for f in findings) / len(findings) if findings else 0.0
    return Envelope(specialist=SPECIALIST, result=report.model_dump(mode="json"), sources=sources,
                    confidence=round(conf, 2), needs_human=bool(reasons), human_review_reasons=reasons,
                    meta=_meta(llm, t0, mark))


def _meta(llm: LLM, t0: float, mark) -> RunMeta:
    u = llm.usage.since(mark)
    return RunMeta(model=u.model, input_tokens=u.input_tokens, output_tokens=u.output_tokens, cost_usd=u.cost_usd,
                   latency_s=round(time.perf_counter() - t0, 2), llm_calls=u.calls)

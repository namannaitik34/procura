"""Bid leveling specialist.

Lines bids up on a common scope (the leveling checklist), finds exclusions and
conditions, prices the gaps, folds in compliance results, and recommends an award.

LLM reads each bid (one call per bid). Code does everything that must be right:
  * verifies every quote and every dollar amount against the bid document
  * re-adds line items and catches arithmetic errors in the bid itself
  * prices scope gaps with a documented plug, in this order:
      1. median of what the OTHER bidders priced that item at (cited)
      2. the estimator's checklist allowance (cited)
      3. unpriced -> a human must price it
  * adds the price of alternates that cure a compliance deviation
  * decides award eligibility from the compliance report, and ranks bids

An award recommendation always needs a person's sign-off: it commits money.
"""

from __future__ import annotations

import json
import statistics
import time
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from ..grounding import ground_source, line_containing
from ..ingest import Document
from ..llm import LLM, LLMRefusal
from ..schemas import (
    Adjustment,
    BidLevelingReport,
    CommercialRisk,
    Envelope,
    LeveledLine,
    PlugMethod,
    RunMeta,
    ScopeItem,
    ScopeStatus,
    Source,
    VendorLevel,
)
from contextvars import ContextVar

from ..units import SYMBOLS, guess_decimal, money_currency, money_in_text, parse_money, parse_week_range

_SYM: ContextVar[str] = ContextVar("currency_symbol", default="$")


def _m(x: float, signed: bool = False) -> str:
    """An amount with the bids' currency symbol: $1,074,000 / €1,074,000 / ₹10,74,000 is shown as ₹1,074,000."""
    s = _SYM.get()
    return f"{'+' if signed and x >= 0 else '-' if x < 0 else ''}{s}{abs(x):,.0f}"

SPECIALIST = "bid_leveling"
SHORT_VALIDITY_DAYS = 45

# ---------------------------------------------------------------------------
# LLM I/O schemas
# ---------------------------------------------------------------------------


class _Cite(BaseModel):
    page: Optional[int]
    quote: Optional[str] = Field(description="VERBATIM text from the bid, or null")


class _Money(_Cite):
    amount_text: Optional[str] = Field(description="The amount exactly as written, e.g. '$1,184,500'")


class _LineItem(_Money):
    description: str
    scope_ids: list[str] = Field(description="Checklist scope_ids this line prices (empty if none)")


class _ScopeRead(_Cite):
    scope_id: str
    status: Literal["included", "excluded", "by_others", "not_addressed", "clarified"]
    note: str


class _Alternate(_Money):
    description: str
    cures_req_ids: list[str] = Field(description="Known deviation req_ids this alternate would fix, else empty")


class _Exclusion(_Cite):
    text: str
    scope_id: Optional[str] = Field(description="Checklist scope_id it relates to, or null if none")


class _Term(_Cite):
    text: Optional[str]


class _BidRead(BaseModel):
    vendor_name: str
    base_total: _Money
    line_items: list[_LineItem]
    scope: list[_ScopeRead]
    alternates: list[_Alternate]
    exclusions: list[_Exclusion]
    lead_time: _Term
    validity_days: Optional[int]
    validity: _Term
    escalation_clause: _Term = Field(description="Any price adjustment / escalation clause; text null if firm price")
    payment_terms: _Term
    warranty: _Term


READ_SYSTEM = """You are a senior construction estimator leveling equipment bids.
Read ONE bid and report what it covers against the leveling checklist.

Rules:
- Every `quote` must be copied character-for-character from the bid; code verifies it. Use null if there is none.
- `amount_text` must be written exactly as in the bid, with its currency and number format (e.g. "$39,000",
  "39.000 €", "39 000 грн", "₹ 3,90,000"). Never compute, convert or estimate amounts.
- The bid may be in any language. Quotes stay in the bid's ORIGINAL language, character for character; never
  translate them. `description`, `note` and `text` fields may be written in English.
- scope: exactly one entry per checklist scope_id.
    included      - bid explicitly includes it (priced or "included")
    excluded      - bid explicitly excludes it or says "not included"
    by_others     - bid says it is by others / by the buyer
    clarified     - included only partly or with conditions (explain in note)
    not_addressed - bid is silent on it
  Silence is not_addressed, never included.
- line_items: each priced line with the scope_ids it pays for.
- alternates: options/adders NOT in the base total. If one would fix a known deviation listed in the prompt,
  put that req_id in cures_req_ids. Unpriced adders ("available as an adder", "on request") have amount_text null.
- exclusions: every exclusion, "by others", qualification or condition in the bid, including ones that do not match
  a checklist item (scope_id null). These hidden exclusions matter most.
- escalation_clause: any clause letting the price change after award (metals index, escalation); text null if firm."""


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def load_checklist(path: str | Path) -> tuple[str, list[ScopeItem]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return data.get("package", ""), [ScopeItem.model_validate(i) for i in data["items"]]


def _src(doc: Document, cite: _Cite, docs: dict[str, Document]) -> Source | None:
    if not cite.quote:
        return None
    s, _ = ground_source(Source(doc_id=doc.doc_id, page=cite.page, quote=cite.quote), docs)
    return s


def _verified_amount(doc: Document, m: _Money, docs: dict[str, Document],
                     decimal: str | None = None) -> tuple[float | None, Source | None]:
    """Amount counts only if the quote is verified AND the amount appears in the quote, or on the same
    document line as the quote (price lists with dot leaders, where the model quotes just the label).
    In the same-line case the citation is widened to the whole line so the amount is visible."""
    s = _src(doc, m, docs)
    decimal = decimal or guess_decimal(" ".join(doc.pages))
    amt = parse_money(m.amount_text, decimal)
    if s is None or not s.verified or amt is None:
        return None, s
    if money_in_text(amt, s.quote, decimal=decimal):
        return amt, s
    line = line_containing(doc, s.page, s.quote)
    if line and money_in_text(amt, line, decimal=decimal):
        return amt, s.model_copy(update={"quote": line})
    return None, s


class _Read(BaseModel):
    """Verified facts from one bid, before cross-bid leveling."""

    vendor_id: str
    vendor_name: str
    base: Optional[float]
    base_src: Optional[Source]
    items_sum: Optional[float]
    scope_price: dict[str, float]  # scope_id -> price this bidder put on it
    scope_price_src: dict[str, Source]
    raw: Any
    sources: list[Source]
    unverified: list[str]
    currency: Optional[str] = None


def _verify_read(vendor_id: str, doc: Document, r: _BidRead) -> _Read:
    docs = {doc.doc_id: doc}
    unverified: list[str] = []
    sources: list[Source] = []
    dec = guess_decimal(" ".join(doc.pages))

    base, base_src = _verified_amount(doc, r.base_total, docs, dec)
    if base_src:
        sources.append(base_src)
    if base is None:
        unverified.append(f"base total '{r.base_total.amount_text}' could not be verified in the bid")

    items_sum = 0.0
    n_items = 0
    scope_price: dict[str, float] = {}
    scope_price_src: dict[str, Source] = {}
    for li in r.line_items:
        amt, s = _verified_amount(doc, li, docs, dec)
        if s:
            sources.append(s)
        if amt is None:
            if li.amount_text and parse_money(li.amount_text, dec) is not None:
                unverified.append(f"line '{li.description}' amount '{li.amount_text}' not verified")
            continue
        items_sum += amt
        n_items += 1
        if len(li.scope_ids) == 1:  # only a single-purpose line is a clean unit price
            scope_price[li.scope_ids[0]] = amt
            scope_price_src[li.scope_ids[0]] = s
    return _Read(
        vendor_id=vendor_id, vendor_name=r.vendor_name, base=base, base_src=base_src,
        items_sum=items_sum if n_items else None, scope_price=scope_price,
        scope_price_src=scope_price_src, raw=r, sources=sources, unverified=unverified,
        currency=money_currency(r.base_total.amount_text)
        or next((money_currency(li.amount_text) for li in r.line_items if money_currency(li.amount_text)), None),
    )


def _plug(scope: ScopeItem, vendor_id: str, reads: list[_Read]) -> tuple[float, PlugMethod, str, list[Source]]:
    others = [(rd.scope_price[scope.scope_id], rd) for rd in reads
              if rd.vendor_id != vendor_id and scope.scope_id in rd.scope_price]
    if others:
        val = float(statistics.median(v for v, _ in others))
        basis = "median of other bidders' prices: " + ", ".join(f"{rd.vendor_name} {_m(v)}" for v, rd in others)
        return val, PlugMethod.OTHER_BIDDERS, basis, [rd.scope_price_src[scope.scope_id] for _, rd in others]
    if scope.allowance_usd is not None:
        return float(scope.allowance_usd), PlugMethod.ALLOWANCE, \
            f"checklist allowance ({scope.allowance_source or 'estimator'})", []
    return 0.0, PlugMethod.UNPRICED, "no bidder priced it and no allowance set", []


def _compliance_view(env: dict | None, long: bool = False) -> tuple[Optional[str], list[str], dict[str, str]]:
    """(recommendation, critical deviation req_ids, req_id -> description) from a compliance Envelope.

    long=True includes the spec sentence (for the model's prompt); the default short form is for people."""
    if not env:
        return None, [], {}
    res = env.get("result", env)
    crit = list(res.get("critical_deviations", []))
    desc = {}
    for f in res.get("findings", []):
        rq = f["requirement"]
        if f["status"] in ("deviates", "missing") or rq["req_id"] in crit:
            sub = f.get("submitted_value")
            if long:
                desc[rq["req_id"]] = f'{rq["attribute"]}: {f["status"]} (spec "{rq["text"]}"; submitted {sub!r})'
            else:
                desc[rq["req_id"]] = (f'{rq["attribute"]} {f["status"]}' + (f' ({sub})' if sub else " (not stated)")
                                      + (f' [spec {rq["section"]}]' if rq.get("section") else ""))
    return res.get("recommendation"), crit, desc


# ---------------------------------------------------------------------------
# main entry
# ---------------------------------------------------------------------------


def level_bids(
    bids: list[tuple[str, Document]],
    checklist: list[ScopeItem],
    llm: LLM,
    *,
    package: str = "",
    compliance: dict[str, dict] | None = None,
) -> Envelope:
    """bids: [(vendor_id, bid document)], compliance: {vendor_id: compliance Envelope dict}."""
    t0 = time.perf_counter()
    mark = llm.usage.mark()
    compliance = compliance or {}
    checklist_txt = "\n".join(f"- {s.scope_id}: {s.description}" for s in checklist)

    reads: list[_Read] = []
    try:
        for vendor_id, doc in bids:
            _, _, dev = _compliance_view(compliance.get(vendor_id), long=True)
            dev_txt = "\n".join(f"- {k}: {v}" for k, v in dev.items()) or "(none supplied)"
            user = (f"<checklist>\n{checklist_txt}\n</checklist>\n\n<known_deviations>\n{dev_txt}\n</known_deviations>\n\n"
                    + doc.render(max_chars=400_000))
            r = llm.parse(system=READ_SYSTEM, user=user, schema=_BidRead, task=f"read_bid_{vendor_id}")
            reads.append(_verify_read(vendor_id, doc, r))
    except LLMRefusal as e:
        return Envelope(specialist=SPECIALIST, result={"error": str(e)}, confidence=0.0, needs_human=True,
                        human_review_reasons=[str(e)], meta=_meta(llm, t0, mark))

    # one currency for the whole comparison: the bids' own. No exchange rates are ever assumed.
    currencies = sorted({rd.currency for rd in reads if rd.currency})
    currency = currencies[0] if len(currencies) == 1 else ("USD" if not currencies else "MIXED")
    _SYM.set(SYMBOLS.get(currency, "" if currency == "MIXED" else currency + " "))

    doc_by_vendor = {v: d for v, d in bids}
    vendors: list[VendorLevel] = []
    review: list[str] = []
    all_sources: list[Source] = []
    claimed = verified = 0

    for rd in reads:
        doc = doc_by_vendor[rd.vendor_id]
        docs = {doc.doc_id: doc}
        r: _BidRead = rd.raw
        all_sources += rd.sources
        review += [f"{rd.vendor_name}: {u}" for u in rd.unverified]
        adjustments: list[Adjustment] = []
        risks: list[CommercialRisk] = []
        unpriced: list[str] = []

        # ---- arithmetic check ----
        if rd.base is not None and rd.items_sum is not None and abs(rd.items_sum - rd.base) > 1:
            diff = rd.items_sum - rd.base
            risks.append(CommercialRisk(
                kind="arithmetic_error", severity="high",
                description=f"Line items add up to {_m(rd.items_sum)} but the stated total is {_m(rd.base)} "
                            f"(difference {_m(diff, True)}). Confirm with the bidder before award.",
                sources=[s for s in [rd.base_src] if s]))
            if diff > 0:
                adjustments.append(Adjustment(
                    kind="arithmetic", amount_usd=diff, description="Carry the higher line-item sum",
                    basis="conservative: leveled on the sum of priced lines, pending bidder confirmation",
                    sources=[s for s in [rd.base_src] if s]))
            review.append(f"{rd.vendor_name}: bid arithmetic does not add up ({_m(diff, True)})")

        # ---- scope lines ----
        scope_reads = {s.scope_id: s for s in r.scope}
        lines: list[LeveledLine] = []
        for item in checklist:
            sr = scope_reads.get(item.scope_id)
            status = ScopeStatus(sr.status) if sr else ScopeStatus.NOT_ADDRESSED
            note = sr.note if sr else "bid read returned nothing for this item"
            ev: list[Source] = []
            if sr and sr.quote:
                s = _src(doc, sr, docs)
                claimed += 1
                if s and s.verified:
                    verified += 1
                    ev.append(s)
                else:
                    if s:
                        ev.append(s)
                    if status in (ScopeStatus.INCLUDED, ScopeStatus.CLARIFIED):
                        note += " | inclusion could not be verified in the bid; treated as not addressed"
                        status = ScopeStatus.NOT_ADDRESSED
            elif status in (ScopeStatus.INCLUDED, ScopeStatus.CLARIFIED):
                note += " | no supporting quote; treated as not addressed"
                status = ScopeStatus.NOT_ADDRESSED

            line = LeveledLine(scope_id=item.scope_id, description=item.description, status=status,
                               bid_amount_usd=rd.scope_price.get(item.scope_id), evidence=ev, note=note)
            gap = status in (ScopeStatus.EXCLUDED, ScopeStatus.BY_OTHERS, ScopeStatus.NOT_ADDRESSED)
            if gap and item.allowance_usd is None and not any(rd2.vendor_id != rd.vendor_id and item.scope_id in rd2.scope_price for rd2 in reads):
                # core scope with no way to price it (e.g. base equipment missing)
                line.plug_method = PlugMethod.UNPRICED
                unpriced.append(f"{item.scope_id} {item.description}")
            elif gap:
                val, method, basis, srcs = _plug(item, rd.vendor_id, reads)
                line.adjustment_usd, line.plug_method, line.plug_basis = val, method, basis
                if method == PlugMethod.UNPRICED:
                    unpriced.append(f"{item.scope_id} {item.description}")
                else:
                    adjustments.append(Adjustment(
                        kind="scope_gap", amount_usd=val, basis=basis,
                        description=f"{item.scope_id} {item.description} ({status.value})",
                        sources=ev + srcs))
            lines.append(line)

        # ---- hidden exclusions (not on the checklist) ----
        for ex in r.exclusions:
            if ex.scope_id:
                continue
            s = _src(doc, ex, docs)
            if s and s.verified:
                risks.append(CommercialRisk(kind="hidden_exclusion", severity="medium",
                                            description=f"Exclusion outside the leveling checklist: {ex.text}",
                                            sources=[s]))

        # ---- commercial terms ----
        def term(t: _Term) -> Source | None:
            s = _src(doc, t, docs)
            return s if s and s.verified else None

        esc = term(r.escalation_clause) if r.escalation_clause.text else None
        if esc:
            risks.append(CommercialRisk(kind="escalation", severity="high",
                                        description=f"Price can change after award: {r.escalation_clause.text}. "
                                                    "Adjusted total excludes this exposure.", sources=[esc]))
            review.append(f"{rd.vendor_name}: price escalation clause, exposure not quantified")
        val_src = term(r.validity)
        validity = r.validity_days if val_src and str(r.validity_days) in (val_src.quote or "") else None
        if validity is not None and validity < SHORT_VALIDITY_DAYS:
            risks.append(CommercialRisk(kind="short_validity", severity="medium",
                                        description=f"Bid valid only {validity} days", sources=[val_src]))
        pay = term(r.payment_terms)
        if pay and "with order" in (pay.quote or "").lower():
            risks.append(CommercialRisk(kind="payment_terms", severity="medium",
                                        description=f"Advance payment required: {r.payment_terms.text}", sources=[pay]))

        lt_src = term(r.lead_time)
        lead = parse_week_range(lt_src.quote) if lt_src else None

        # ---- compliance ----
        comp_rec, crit, dev_desc = _compliance_view(compliance.get(rd.vendor_id))
        cured: set[str] = set()
        curable_unpriced: set[str] = set()
        for alt in r.alternates:
            ids = [i for i in alt.cures_req_ids if i in dev_desc]
            if not ids:
                continue
            amt, s = _verified_amount(doc, alt, docs)
            if amt is not None:
                adjustments.append(Adjustment(kind="compliance_cure", amount_usd=amt,
                                              description=f"{alt.description} (cures {', '.join(ids)})",
                                              basis="bidder's own alternate price", sources=[s]))
                cured.update(ids)
            elif s and s.verified:
                curable_unpriced.update(ids)
                unpriced.append(f"cure for {', '.join(ids)}: {alt.description} (bidder gave no price)")
        open_crit = [c for c in crit if c not in cured]
        if rd.vendor_id not in compliance:
            eligibility, why = "eligible", "compliance not checked"
            risks.append(CommercialRisk(kind="non_compliance", severity="medium",
                                        description="No compliance report supplied; technical acceptability unknown"))
        elif [c for c in open_crit if c not in curable_unpriced]:
            hard = [c for c in open_crit if c not in curable_unpriced]
            eligibility = "ineligible"
            why = "uncured critical deviations: " + "; ".join(dev_desc.get(c, c) for c in hard)
        elif open_crit or cured:
            eligibility = "conditional"
            parts = []
            if cured:
                parts.append("deviations cured by priced alternates: " + ", ".join(sorted(cured)))
            if open_crit:
                parts.append("must still price/cure: " + "; ".join(dev_desc.get(c, c) for c in open_crit))
            why = "; ".join(parts)
        else:
            eligibility, why = "eligible", f"compliance recommendation: {comp_rec}"
        if eligibility != "eligible":
            risks.append(CommercialRisk(kind="non_compliance",
                                        severity="high" if eligibility == "ineligible" else "medium",
                                        description=why))
        if unpriced:
            review.append(f"{rd.vendor_name}: unpriced gaps: " + "; ".join(unpriced))

        base_for_total = rd.base
        adjusted = None if base_for_total is None else round(base_for_total + sum(a.amount_usd for a in adjustments), 2)
        for a in adjustments:
            all_sources += a.sources

        vendors.append(VendorLevel(
            vendor_id=rd.vendor_id, vendor_name=rd.vendor_name, base_bid_usd=rd.base,
            line_items_sum_usd=rd.items_sum, adjustments=adjustments, adjusted_total_usd=adjusted,
            unpriced_gaps=unpriced, lines=lines, risks=risks, lead_time_weeks=lead, lead_time_source=lt_src,
            validity_days=validity, compliance_recommendation=comp_rec, critical_deviations=crit,
            award_eligibility=eligibility, eligibility_reason=why,
        ))

    # ---- rank and recommend ----
    order = {"eligible": 0, "conditional": 1, "ineligible": 2}
    ranked = sorted(vendors, key=lambda v: (v.award_eligibility == "ineligible", v.adjusted_total_usd is None,
                                            v.adjusted_total_usd or 0, order[v.award_eligibility]))
    for i, v in enumerate(ranked, 1):
        v.rank = i
    contenders = [v for v in ranked if v.award_eligibility != "ineligible" and v.adjusted_total_usd is not None]
    rec = contenders[0] if contenders else None
    runner = contenders[1] if len(contenders) > 1 else None

    reasons: list[str] = []
    if rec:
        reasons.append(f"{rec.vendor_name} has the lowest leveled total of the technically acceptable bids: "
                       f"{_m(rec.adjusted_total_usd)} (base {_m(rec.base_bid_usd)} + "
                       f"{_m(rec.adjusted_total_usd - rec.base_bid_usd)} adjustments).")
        if rec.eligibility_reason == "compliance not checked":
            reasons.append("WARNING: technical compliance was not checked for this bidder. Run "
                           "check_submittal_compliance and re-level before award.")
            review.append(f"{rec.vendor_name}: recommended without a compliance check")
        if rec.award_eligibility == "conditional":
            reasons.append(f"Award is CONDITIONAL: {rec.eligibility_reason}.")
        if rec.unpriced_gaps:
            reasons.append("Unpriced items to settle before award: " + "; ".join(rec.unpriced_gaps) + ".")
        if runner:
            spread = runner.adjusted_total_usd - rec.adjusted_total_usd
            reasons.append(f"Runner-up {runner.vendor_name} at {_m(runner.adjusted_total_usd)} "
                           f"({_m(spread, True)}, {runner.award_eligibility}).")
        if rec.lead_time_weeks:
            reasons.append(f"Quoted lead time {rec.lead_time_weeks[0]:g}-{rec.lead_time_weeks[1]:g} weeks; "
                           "check against the need-by date with the delivery-risk specialist.")
    else:
        reasons.append("No technically acceptable bid. Rebid or negotiate cures before award.")
    for v in ranked:
        if v.award_eligibility == "ineligible":
            low = " although its base bid is the lowest" if v.base_bid_usd == min(
                (x.base_bid_usd for x in vendors if x.base_bid_usd is not None), default=None) else ""
            reasons.append(f"{v.vendor_name} excluded{low}: {v.eligibility_reason}.")

    if currency == "MIXED":
        warn = (f"Bids are in different currencies ({', '.join(currencies)}). Amounts are NOT converted; convert them "
                "to one currency at an agreed rate before this comparison means anything.")
        reasons.insert(0, warn)
        review.append(warn)
    report = BidLevelingReport(
        package=package, vendors=ranked, recommended_vendor_id=rec.vendor_id if rec else None,
        runner_up_vendor_id=runner.vendor_id if runner else None, award_reasons=reasons,
        spread_usd=(runner.adjusted_total_usd - rec.adjusted_total_usd) if rec and runner else None,
        currency=currency,
    )

    review.insert(0, "Award recommendations commit money; an estimator must sign off.")
    ver_rate = verified / claimed if claimed else 0.0
    gap_pen = 0.1 * sum(len(v.unpriced_gaps) for v in vendors if v is rec)
    conf = max(0.0, min(0.95, 0.5 + 0.45 * ver_rate - gap_pen - 0.05 * sum(bool(rd.unverified) for rd in reads)))

    return Envelope(
        specialist=SPECIALIST, result=report.model_dump(mode="json"), sources=all_sources,
        confidence=round(conf, 2), needs_human=True, human_review_reasons=review, meta=_meta(llm, t0, mark),
    )


# ---------------------------------------------------------------------------
# Scope checklist built from the spec, when the buyer did not upload one
# ---------------------------------------------------------------------------


class _ChecklistLine(BaseModel):
    description: str = Field(description="Short English name, with catalogue number and quantity when the row has them")
    page: int
    quote: str = Field(description="The row or sentence copied VERBATIM from the spec")
    allowance_text: Optional[str] = Field(default=None, description="A price the spec itself states for this line, "
                                                                     "as written; null when it states none")


class _ChecklistRead(BaseModel):
    items: list[_ChecklistLine]


CHECKLIST_SYSTEM = """You are a senior estimator. From this procurement specification, list what every bid must price,
so that bids can be compared line by line.
- One entry per line of the goods or works list (for example each row of a parts table, with its quantity), in order.
- Add separate entries only for other things the spec says must be included in the price (delivery to site,
  installation, training, documentation), when it says so.
- `quote` is copied character-for-character from the spec, in its original language (code verifies it); `page` is the
  <page n> it is on. `description` is a short English name.
- Never invent items or prices. `allowance_text` only when the spec itself states a price for that line."""


def checklist_from_spec(spec: Document, llm: LLM) -> tuple[list[ScopeItem], list[Source], list[str]]:
    """(items, their sources in the spec, dropped lines). Every item must quote the spec; invented ones are dropped."""
    out = llm.parse(system=CHECKLIST_SYSTEM, user=spec.render(max_chars=400_000), schema=_ChecklistRead,
                    task="build_checklist")
    docs = {spec.doc_id: spec}
    dec = guess_decimal(" ".join(spec.pages))
    items: list[ScopeItem] = []
    sources: list[Source] = []
    dropped: list[str] = []
    for it in out.items:
        s, _ = ground_source(Source(doc_id=spec.doc_id, page=it.page, quote=it.quote), docs)
        if not s.verified:
            dropped.append(f"'{it.description}': quote not found in the spec; dropped")
            continue
        allowance = parse_money(it.allowance_text, dec) if it.allowance_text else None
        items.append(ScopeItem(scope_id=f"S{len(items) + 1}", description=it.description[:200],
                               allowance_usd=allowance,
                               allowance_source=f"price stated in the spec, p.{s.page}" if allowance else None))
        sources.append(s)
    return items, sources, dropped


def _meta(llm: LLM, t0: float, mark=None) -> RunMeta:
    u = llm.usage.since(mark) if mark else llm.usage
    return RunMeta(model=u.model, input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                   cost_usd=u.cost_usd, latency_s=round(time.perf_counter() - t0, 2), llm_calls=u.calls)

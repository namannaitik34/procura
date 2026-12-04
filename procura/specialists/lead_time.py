"""Lead-time prediction specialist: honest delivery ranges, not single guesses.

A vendor's "44-48 weeks" is not a delivery date. Three things turn it into one:
  1. When the clock starts: "after receipt of order" vs "after approved submittals".
     If submittals are not approved yet, the review cycle is added (sampled from
     this project's submittal-cycle history).
  2. How much quotes slip: actual/quoted ratios for this equipment category from
     the lead-time history, bootstrapped.
  3. Transit to site.

A Monte Carlo simulation combines them into P10/P50/P90 arrival dates. Every
driver is listed with the rows it came from, and every assumption is named.
No LLM: same inputs give the same forecast, at zero cost.
"""

from __future__ import annotations

import random
import re
import statistics
import zlib
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

from ..schemas import LeadTimeForecast, Source
from ..tables import Row
from ..units import parse_week_range

SAMPLES = 4000
TRANSIT_WEEKS = (1.0, 2.0)  # uniform, factory to site (assumption, stated in output)
SUBMIT_AFTER_PO_WEEKS = 2.0  # first submittal goes in 2 weeks after PO (assumption)
DEFAULT_CYCLE_WEEKS = (3.0, 5.0, 10.0)  # triangular low/mode/high when no cycle history
MIN_CATEGORY_N = 3

CATEGORIES = {  # English, German, French, Spanish, Italian, Polish, Dutch, Russian, Ukrainian
    "switchboard": r"switchboard|switchgear|schaltanlage|hauptverteil|niederspannungsverteil|tableau (général|basse)|"
                   r"cuadro (general|eléctrico)|quadro (generale|elettrico)|rozdzielnic|schakelinstallatie|"
                   r"распредел\w* (щит|устройств)|\bгрщ\b|\bнку\b|розподіл\w* (щит|пристр)|\bгрщ\b",
    "generator": r"generator|genset|stromaggregat|groupe électrogène|grupo electrógeno|gruppo elettrogeno|"
                 r"agregat prądotwórczy|aggregaat|генератор|дизель-?генератор|\bдгу\b|\bдес\b",
    "transformer": r"transformer|transformator|transformateur|transformador|trasformatore|трансформатор",
    "chiller": r"chiller|kältemaschine|kaltwassersatz|groupe froid|enfriadora|refrigeratore|agregat chłodniczy|"
               r"холодильн\w* машин|чиллер|холодильн\w* установ",
    "ups": r"\bups\b|uninterruptible|\busv\b|onduleur|\bsai\b|\bups\b|zasilacz awaryjny|\bибп\b|\bдбж\b|"
           r"бесперебойн|безперебійн",
}


def categorize(description: str) -> Optional[str]:
    for cat, pat in CATEGORIES.items():
        if re.search(pat, description or "", re.I):
            return cat
    return None


# When does the vendor's clock start? "after approved drawings" vs "after receipt of order", in the main languages.
_APPROVAL = (r"approv|release|drawings|freigabe|genehmig|zeichnung|approbation|validation des plans|aprobaci|"
             r"approvazion|zatwierdz|akceptacj|goedkeur|одобрен|утвержд|согласован|чертеж|затвердж|погоджен|креслен")
_ORDER = (r"(receipt of|after|from)\s+(the\s+)?(order|po\b|purchase order)|\baro\b|auftrag|bestellung|"
          r"commande|pedido|ordine|zamówieni|bestelling|opdracht|заказ|договор|замовлен|контракт")


def clock_basis(quote_text: str) -> str:
    t = (quote_text or "").lower()
    if re.search(_APPROVAL, t):
        return "approval"
    if re.search(_ORDER, t, re.I):
        return "order"
    return "unknown"


@dataclass
class LeadItem:
    tag: str
    description: str
    vendor: Optional[str]
    quoted_text: str
    po_date: Optional[date]
    po_status: str  # placed | planned
    submittal_status: str  # approved | under_review | revise_resubmit | not_submitted
    submittal_date: Optional[date]
    promised_ship: Optional[date] = None
    sources: list[Source] = field(default_factory=list)

    @classmethod
    def from_row(cls, r: Row) -> "LeadItem":
        return cls(
            tag=r.get("tag"), description=r.get("description"), vendor=r.get("vendor") or None,
            quoted_text=r.get("quoted_lead_time"), po_date=r.date("po_date"),
            po_status=r.get("po_status") or "placed", submittal_status=r.get("submittal_status") or "not_submitted",
            submittal_date=r.date("submittal_date"), promised_ship=r.date("promised_ship_date"),
            sources=[r.source],
        )


@dataclass
class Forecast:
    result: LeadTimeForecast
    arrivals: list[int]  # date ordinals, one per sample
    po_to_arrival_days: list[float]  # for "latest order date" calculations


def _q(vals: list[float], p: float) -> float:
    s = sorted(vals)
    k = min(len(s) - 1, max(0, round(p * (len(s) - 1))))
    return s[k]


def forecast(
    item: LeadItem,
    history: list[Row],
    cycles: list[Row],
    as_of: date,
    *,
    approve_now: bool = False,
    quoted_override: Optional[tuple[float, float]] = None,
    quoted_text_override: Optional[str] = None,
    samples: int = SAMPLES,
) -> Forecast:
    rng = random.Random(zlib.crc32(f"{item.tag}|{approve_now}|{quoted_override}".encode()))
    drivers: list[str] = []
    assumptions: list[str] = []
    sources: list[Source] = list(item.sources)
    conf = 0.85
    human = False

    quoted_text = quoted_text_override or item.quoted_text
    quoted = quoted_override or parse_week_range(quoted_text)
    basis = clock_basis(quoted_text)
    cat = categorize(item.description)

    if quoted is None:
        return Forecast(LeadTimeForecast(
            tag=item.tag, description=item.description, vendor=item.vendor, category=cat,
            drivers=["No quoted lead time could be read; cannot forecast."], confidence=0.0,
            needs_human=True, sources=sources), [], [])

    # ---- slip ratios from history ----
    cat_rows = [r for r in history if r.get("category") == cat] if cat else []
    pooled = False
    if len(cat_rows) < MIN_CATEGORY_N:
        cat_rows = history
        pooled = True
        conf -= 0.35
        human = True
        drivers.append(f"No {cat or 'matching'} history (need {MIN_CATEGORY_N}+ records); used all categories pooled.")
    ratios = [float(r.get("actual_weeks")) / float(r.get("quoted_weeks")) for r in cat_rows]
    sources += [r.source for r in cat_rows]
    n = len(ratios)
    if not pooled:
        if n < 5:
            conf -= 0.15
        drivers.append(f"Quotes for {cat} slipped by a median {(_q(ratios, .5) - 1) * 100:.0f}% "
                       f"(P90 {(_q(ratios, .9) - 1) * 100:.0f}%) across {n} past orders.")
        hist_q = [float(r.get("quoted_weeks")) for r in cat_rows]
        mid = sum(quoted) / 2
        if mid < min(hist_q) or mid > max(hist_q):
            drivers.append(f"Quoted {mid:g} weeks is outside the {min(hist_q):g}-{max(hist_q):g} week range "
                           f"seen for {cat}; treat the quote with caution.")
            conf -= 0.1

    # ---- clock start ----
    cyc_rows = [r for r in cycles if r.get("category") == cat] if cat else []
    cyc = [float(r.get("weeks_to_approval")) for r in cyc_rows]
    sources += [r.source for r in cyc_rows]

    def cycle_weeks() -> float:
        if cyc:
            return rng.choice(cyc)
        return rng.triangular(DEFAULT_CYCLE_WEEKS[0], DEFAULT_CYCLE_WEEKS[2], DEFAULT_CYCLE_WEEKS[1])

    if basis == "unknown":
        basis_used = "approval"
        assumptions.append("Quote does not say when the clock starts; assumed after submittal approval (later of the two).")
        conf -= 0.1
    else:
        basis_used = basis

    po = item.po_date or as_of
    if item.po_status == "planned" and po < as_of:
        drivers.append(f"PO was planned for {po} and is not placed yet: overdue.")
        po = as_of
    if item.po_status == "planned":
        drivers.append(f"PO not placed yet; planned for {po}.")

    status = item.submittal_status
    if basis_used == "approval":
        if status == "approved" and item.submittal_date:
            drivers.append(f"Clock started at submittal approval on {item.submittal_date}.")
        elif approve_now:
            drivers.append(f"What-if: submittal approved on {as_of}.")
        elif status == "revise_resubmit":
            drivers.append("Submittal returned 'revise and resubmit': the vendor's clock has NOT started; "
                           "another review cycle is added.")
        elif status == "under_review":
            drivers.append(f"Submittal under review since {item.submittal_date}; clock starts at approval.")
        else:
            drivers.append("Submittal not yet submitted: clock starts only after submittal and review.")
            assumptions.append(f"First submittal {SUBMIT_AFTER_PO_WEEKS:g} weeks after PO.")
        if status != "approved" and not approve_now:
            if cyc:
                drivers.append(f"Review cycle sampled from {len(cyc)} past {cat} submittals "
                               f"({min(cyc):g}-{max(cyc):g} weeks).")
            else:
                assumptions.append(f"No review-cycle history for {cat}; assumed {DEFAULT_CYCLE_WEEKS[0]:g}-"
                                   f"{DEFAULT_CYCLE_WEEKS[2]:g} weeks (mode {DEFAULT_CYCLE_WEEKS[1]:g}).")
    assumptions.append(f"Transit {TRANSIT_WEEKS[0]:g}-{TRANSIT_WEEKS[1]:g} weeks, uniform.")

    def clock_start() -> date:
        if basis_used == "order":
            return po
        if status == "approved" and item.submittal_date:
            return item.submittal_date
        if approve_now:
            return as_of
        if status == "revise_resubmit":
            return as_of + timedelta(weeks=cycle_weeks())
        if status == "under_review":
            start = item.submittal_date or as_of
            return max(as_of, start + timedelta(weeks=cycle_weeks()))
        submit = max(as_of, po + timedelta(weeks=SUBMIT_AFTER_PO_WEEKS))
        return submit + timedelta(weeks=cycle_weeks())

    arrivals: list[int] = []
    starts: list[int] = []
    durations: list[float] = []
    for _ in range(samples):
        cs = clock_start()
        mfg = rng.uniform(*quoted) * rng.choice(ratios)
        dur_days = (mfg + rng.uniform(*TRANSIT_WEEKS)) * 7
        arr = cs + timedelta(days=dur_days)
        arrivals.append(arr.toordinal())
        starts.append(cs.toordinal())
        durations.append((arr - po).days)  # PO-to-site, for "latest PO date" what-ifs

    d = lambda o: date.fromordinal(int(o)).isoformat()  # noqa: E731
    p50 = _q(arrivals, .5)
    if item.promised_ship and not quoted_override:
        drivers.append(f"Vendor promised ship date {item.promised_ship}; forecast P50 arrival {d(p50)}.")

    conf = round(max(0.05, min(0.95, conf)), 2)
    return Forecast(
        LeadTimeForecast(
            tag=item.tag, description=item.description, vendor=item.vendor, category=cat,
            quoted_weeks=quoted, clock_basis=basis, clock_start_p50=d(_q(starts, .5)),
            arrival_p10=d(_q(arrivals, .1)), arrival_p50=d(p50), arrival_p90=d(_q(arrivals, .9)),
            weeks_from_as_of_p50=round((p50 - as_of.toordinal()) / 7, 1),
            slip_ratio_p50=round(statistics.median(ratios), 3), history_n=n, drivers=drivers,
            assumptions=assumptions, confidence=conf, needs_human=human or conf < 0.6, sources=sources,
        ),
        arrivals, durations,
    )

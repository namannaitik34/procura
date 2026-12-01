"""Schedule & delivery-risk specialist.

Joins the schedule and the procurement log (records from systems that were never
designed to talk to each other, linked by normalised equipment tag), forecasts
each item's arrival with the lead-time specialist, and ranks what will really
hold up the project:

  need-by   = install start - receiving buffer
  P(late)   = share of simulated arrivals after need-by
  impact    = expected days of slip beyond the activity's total float

Then it tests actions as what-ifs on the same simulation, so each suggested
action carries the probability of being late *after* taking it:
  * get the submittal approved now
  * latest PO date that still gives 80% on-time
  * award to another acceptable bidder with a shorter lead time (from bid leveling)
and escalates when no procurement action recovers the date.
"""

from __future__ import annotations

import statistics
import time
from datetime import date, timedelta
from typing import Any, Optional

from ..schemas import DeliveryRiskItem, DeliveryRiskReport, Envelope, RiskAction, RunMeta, Source
from ..tables import Row, norm_tag
from .lead_time import TRANSIT_WEEKS, Forecast, LeadItem, _q, forecast

SPECIALIST = "delivery_risk"
RECEIVING_BUFFER_DAYS = 14
ON_TIME_TARGET = 0.8


def _p_late(fc: Forecast, need_by: date) -> float:
    if not fc.arrivals:
        return 1.0
    nb = need_by.toordinal()
    return sum(a > nb for a in fc.arrivals) / len(fc.arrivals)


def _alternates(leveling: dict | None) -> tuple[Optional[dict], list[dict]]:
    """(recommended vendor, other acceptable vendors) from a bid-leveling Envelope."""
    if not leveling:
        return None, []
    res = leveling.get("result", leveling)
    vendors = res.get("vendors", [])
    rec = next((v for v in vendors if v["vendor_id"] == res.get("recommended_vendor_id")), None)
    others = [v for v in vendors if v is not rec and v.get("award_eligibility") != "ineligible"
              and v.get("lead_time_weeks")]
    return rec, others


def assess(
    schedule: list[Row],
    log: list[Row],
    history: list[Row],
    cycles: list[Row],
    as_of: date,
    *,
    receiving_buffer_days: int = RECEIVING_BUFFER_DAYS,
    leveling: dict | None = None,
    leveling_tag: str | None = None,
) -> Envelope:
    t0 = time.perf_counter()
    sched = {norm_tag(r.get("equipment_tag")): r for r in schedule if r.get("equipment_tag")}
    logs = {norm_tag(r.get("tag")): r for r in log if r.get("tag")}
    review: list[str] = []
    items: list[DeliveryRiskItem] = []
    unlinked: list[str] = []
    sources: dict[tuple, Source] = {}

    for key in sorted(set(sched) - set(logs)):
        r = sched[key]
        msg = (f"Schedule activity {r.get('activity_id')} '{r.get('activity_name')}' (tag {r.get('equipment_tag')}) "
               "has no procurement record: is it bought, and by whom?")
        unlinked.append(msg)
        items.append(DeliveryRiskItem(tag=r.get("equipment_tag"), description=r.get("activity_name"),
                                      activity_id=r.get("activity_id"), activity_name=r.get("activity_name"),
                                      severity="unlinked", reasons=[msg],
                                      actions=[RiskAction(action="Confirm who procures this item and add it to "
                                                          "the procurement log", trigger="no matching PO record")]))
        sources[(r.source.doc_id, r.source.row)] = r.source
    for key in sorted(set(logs) - set(sched)):
        r = logs[key]
        msg = (f"Procurement record {r.get('tag')} '{r.get('description')}' has no schedule activity: "
               "its need-by date is unknown.")
        unlinked.append(msg)
        items.append(DeliveryRiskItem(tag=r.get("tag"), description=r.get("description"), severity="unlinked",
                                      reasons=[msg],
                                      actions=[RiskAction(action="Add an install activity or need-by date "
                                                          "to the schedule", trigger="no matching activity")]))
        sources[(r.source.doc_id, r.source.row)] = r.source

    rec_vendor, alt_vendors = _alternates(leveling)
    lev_key = norm_tag(leveling_tag) if leveling_tag else None

    for key in sorted(set(sched) & set(logs)):
        s, lg = sched[key], logs[key]
        item = LeadItem.from_row(lg)
        item.sources.append(s.source)
        start = s.date("start")
        need_by = start - timedelta(days=receiving_buffer_days)
        tf = int(s.get("total_float_days") or 0)
        reasons: list[str] = []
        actions: list[RiskAction] = []

        q_override = q_text = None
        using_award = key == lev_key and rec_vendor and rec_vendor.get("lead_time_weeks")
        if using_award:
            q_override = tuple(rec_vendor["lead_time_weeks"])
            src = rec_vendor.get("lead_time_source") or {}
            q_text = src.get("quote") or item.quoted_text
            item.vendor = rec_vendor["vendor_name"]
            if src:
                item.sources.append(Source.model_validate(src))
            reasons.append(f"Using recommended bidder {rec_vendor['vendor_name']}'s quoted lead time from bid leveling.")

        fc = forecast(item, history, cycles, as_of, quoted_override=q_override, quoted_text_override=q_text)
        for src in fc.result.sources:
            sources[(src.doc_id, src.row, src.page)] = src
        if not fc.arrivals:
            items.append(DeliveryRiskItem(tag=lg.get("tag"), description=lg.get("description"),
                                          activity_id=s.get("activity_id"), activity_name=s.get("activity_name"),
                                          need_by=need_by.isoformat(), total_float_days=tf, forecast=fc.result,
                                          severity="high", reasons=["No usable lead time; cannot forecast."],
                                          actions=[RiskAction(action="Get a written lead time from the vendor",
                                                              trigger="lead time missing or unreadable")]))
            continue

        nb = need_by.toordinal()
        late = [a - nb for a in fc.arrivals]
        p_late = _p_late(fc, need_by)
        slip = [max(0, d - tf) for d in late]
        exp_slip = statistics.mean(slip)
        late_p90 = max(0.0, _q(late, .9))

        reasons.append(f"Need on site by {need_by} ({receiving_buffer_days}-day buffer before "
                       f"{s.get('activity_id')} starts {start}); forecast arrival P50 {fc.result.arrival_p50}, "
                       f"P90 {fc.result.arrival_p90}.")
        reasons.append(f"P(late) {p_late:.0%}; total float {tf} days; expected slip to the activity "
                       f"beyond float {exp_slip:.0f} days.")
        if lg.date("promised_ship_date"):
            ps = lg.date("promised_ship_date")
            if ps + timedelta(weeks=TRANSIT_WEEKS[0]) > need_by:
                reasons.append(f"Vendor's own promised ship date {ps} already misses the need-by date.")

        # ---- what-if actions ----
        if fc.result.clock_basis in ("approval", "unknown") and item.submittal_status != "approved":
            fc2 = forecast(item, history, cycles, as_of, approve_now=True,
                           quoted_override=q_override, quoted_text_override=q_text)
            what = {
                "not_submitted": "Release the PO and fast-track the submittal: vendor submits this week, "
                                 "same-week review and approval",
                "revise_resubmit": "Close out the review comments with the vendor now and approve the resubmittal "
                                   "in a joint review meeting",
            }.get(item.submittal_status, "Expedite the open review: approve this week")
            actions.append(RiskAction(
                action=what,
                trigger=f"submittal status '{item.submittal_status}': the vendor's clock has not started",
                # Releasing a PO commits money: a person signs off. Pushing an open review does not.
                p_late_after=round(_p_late(fc2, need_by), 2), needs_approval=item.po_status == "planned"))
        if item.po_status == "planned":
            dur80 = _q(fc.po_to_arrival_days, ON_TIME_TARGET)
            latest = need_by - timedelta(days=dur80)
            if latest >= as_of:
                actions.append(RiskAction(action=f"Place the PO no later than {latest} (80% on-time)",
                                          trigger=f"PO planned for {item.po_date}", needs_approval=True))
            else:
                actions.append(RiskAction(action=f"PO needed by {latest} for 80% on-time, which has already "
                                                 "passed: order immediately and pursue other actions",
                                          trigger=f"PO planned for {item.po_date}", needs_approval=True))
        if using_award:
            for alt in alt_vendors:
                lo, hi = alt["lead_time_weeks"]
                alt_src = alt.get("lead_time_source") or {}
                fca = forecast(item, history, cycles, as_of, quoted_override=(lo, hi),
                               quoted_text_override=alt_src.get("quote") or q_text)
                pa = _p_late(fca, need_by)
                cost = None
                if alt.get("adjusted_total_usd") is not None and rec_vendor.get("adjusted_total_usd") is not None:
                    cost = round(alt["adjusted_total_usd"] - rec_vendor["adjusted_total_usd"], 2)
                if pa <= p_late - 0.15:
                    actions.append(RiskAction(
                        action=f"Award to {alt['vendor_name']} instead ({lo:g}-{hi:g} weeks quoted, "
                               f"{alt['award_eligibility']})",
                        trigger=f"recommended bidder's lead time gives P(late) {p_late:.0%}",
                        p_late_after=round(pa, 2), cost_usd=cost, needs_approval=True))

        sev = ("high" if p_late >= 0.5 and (tf <= 5 or exp_slip >= 7)
               else "medium" if p_late >= 0.2 else "low")
        recovered = [a for a in actions if a.p_late_after is not None and a.p_late_after < 0.5]
        if sev == "high":
            actions.append(RiskAction(action="Ask the vendor for an expedited production slot and a firm ship date "
                                             "in writing", trigger="high delivery risk", needs_approval=False))
            if not recovered:
                actions.append(RiskAction(
                    action="Escalate to the project manager: no procurement action modelled here recovers the date. "
                           "Options: resequence work, temporary or rental equipment, or move the milestone",
                    trigger=f"P(late) {p_late:.0%} with every modelled action still >= 50%", needs_approval=True))
            review.append(f"{lg.get('tag')}: high delivery risk, P(late) {p_late:.0%}")
        if fc.result.needs_human:
            review.append(f"{lg.get('tag')}: low-confidence forecast ({fc.result.confidence})")

        items.append(DeliveryRiskItem(
            tag=lg.get("tag"), description=lg.get("description"), activity_id=s.get("activity_id"),
            activity_name=s.get("activity_name"), need_by=need_by.isoformat(), total_float_days=tf,
            forecast=fc.result, p_late=round(p_late, 2), late_days_p90=round(late_p90, 1),
            expected_critical_slip_days=round(exp_slip, 1), severity=sev, reasons=reasons, actions=actions,
        ))

    order = {"high": 0, "unlinked": 1, "medium": 2, "low": 3}
    items.sort(key=lambda i: (order[i.severity], -(i.expected_critical_slip_days or 0), -(i.p_late or 0)))
    for n, i in enumerate(items, 1):
        i.rank = n
    top = [f"#{i.rank} {i.tag} ({i.severity}): " + (
           f"P(late) {i.p_late:.0%}, expected slip beyond float {i.expected_critical_slip_days:.0f} days"
           if i.p_late is not None else "cannot forecast")
           for i in items if i.severity in ("high", "medium")]
    review += [f"Unlinked record: {u}" for u in unlinked]

    fcs = [i.forecast.confidence for i in items if i.forecast]
    conf = round(statistics.mean(fcs) * (0.9 if unlinked else 1.0), 2) if fcs else 0.0
    report = DeliveryRiskReport(as_of=as_of.isoformat(), items=items, top_risks=top, unlinked_records=unlinked)
    return Envelope(
        specialist=SPECIALIST, result=report.model_dump(mode="json"), sources=list(sources.values()),
        confidence=conf, needs_human=bool(review), human_review_reasons=review,
        meta=RunMeta(model="none (deterministic Monte Carlo)", latency_s=round(time.perf_counter() - t0, 3)),
    )


def forecast_one(row: Row, history: list[Row], cycles: list[Row], as_of: date) -> dict[str, Any]:
    return forecast(LeadItem.from_row(row), history, cycles, as_of).result.model_dump(mode="json")

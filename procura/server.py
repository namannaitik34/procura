"""MCP server: exposes each Procura specialist as a tool Amber can call.

Run:  procura-mcp            (stdio, for Amber or any MCP client)
      procura-mcp --http     (streamable HTTP)
"""

from __future__ import annotations

import sys
from typing import Any

from mcp.server.mcpserver import MCPServer

from . import api

server = MCPServer(
    name="procura",
    title="Procura procurement specialists",
    instructions=(
        "Specialist agents for construction procurement. Every tool returns an Envelope: "
        "result, sources (doc/page/quote, each verified against the document), confidence 0-1, "
        "needs_human and human_review_reasons. If needs_human is true, do not act on the result "
        "without a person's sign-off."
    ),
    version="0.1.0",
)


@server.tool(
    title="Extract spec requirements",
    description=(
        "Read a specification section (PDF/MD/TXT path) and return every checkable requirement, "
        "each with a verbatim quote and page verified against the spec. Reuse the output as the "
        "`requirements` input of check_submittal_compliance to score several vendors on the same list."
    ),
)
def extract_spec_requirements(spec_path: str) -> dict[str, Any]:
    return api.run_extract_requirements(spec_path)


@server.tool(
    title="Check submittal compliance",
    description=(
        "Check a vendor's submittal documents against a specification section. Returns one finding per "
        "requirement (complies / deviates / missing / needs_review) citing both the spec and the "
        "submittal page, a confidence per finding, and an approve / revise_and_resubmit recommendation."
    ),
)
def check_submittal_compliance(
    spec_path: str,
    submittal_paths: list[str],
    vendor: str,
    package: str = "",
    requirements: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return api.run_compliance(spec_path, submittal_paths, vendor, package, requirements)


@server.tool(
    title="Level bids",
    description=(
        "Level several vendors' bids for one package on a common scope checklist (JSON path). Finds "
        "exclusions, 'by others' items and hidden conditions, re-adds each bid's arithmetic, prices gaps "
        "(median of other bidders' prices, else the checklist allowance, else flagged unpriced), adds "
        "alternates that cure compliance deviations, and recommends an award with reasons. "
        "bids: [{vendor_id, bid_path}]. compliance (optional): {vendor_id: Envelope returned by "
        "check_submittal_compliance}; without it technical acceptability is not checked. "
        "Always returns needs_human=true: an award commits money."
    ),
)
def level_bids(
    bids: list[dict[str, str]],
    checklist_path: str,
    compliance: dict[str, dict[str, Any]] | None = None,
    package: str = "",
) -> dict[str, Any]:
    return api.run_level_bids(bids, checklist_path, compliance, package)


@server.tool(
    title="Pre-qualify vendor",
    description=(
        "Check whether a seller can be awarded at all, from its company papers (questionnaire, insurance "
        "certificate, bonding letter, safety record, licences, declarations). Default criteria: licence, general "
        "liability >= $2M, insurance in force through `required_through`, workers' comp, bonding capacity >= the "
        "seller's leveled bid, EMR <= 1.0, TRIR, years in business, similar projects, financials, debarment "
        "declaration; pass criteria_path to use your own JSON. Code checks every quote, amount and expiry date, and "
        "flags documents that disagree with each other. Returns prequalified / conditional / not_prequalified / "
        "needs_review, the documents to request from the seller, and (with a level_bids Envelope as `leveling`) "
        "whether the recommended award can stand."
    ),
)
def prequalify_vendor(document_paths: list[str], vendor_id: str, vendor: str = "", criteria_path: str | None = None,
                      as_of: str | None = None, required_through: str | None = None,
                      leveling: dict[str, Any] | None = None) -> dict[str, Any]:
    return api.run_prequalification(document_paths, vendor_id, vendor, criteria_path, as_of, required_through,
                                    leveling)


@server.tool(
    title="Predict lead time",
    description=(
        "Forecast when one procurement-log item (by equipment tag) will arrive on site, as P10/P50/P90 dates. "
        "Accounts for when the vendor's clock starts (order vs submittal approval, adding the review cycle if "
        "not yet approved), how much quotes for that equipment category have slipped historically, and transit. "
        "Lists every driver and assumption with the CSV rows used. as_of: ISO date (default today)."
    ),
)
def predict_lead_time(procurement_log_path: str, tag: str, as_of: str | None = None,
                      history_path: str | None = None, cycles_path: str | None = None) -> dict[str, Any]:
    return api.run_lead_time(procurement_log_path, tag, as_of, history_path, cycles_path)


@server.tool(
    title="Assess delivery risk",
    description=(
        "Link the schedule (CSV: activity_id, activity_name, equipment_tag, start, finish, total_float_days) to "
        "the procurement log by equipment tag, forecast every item's arrival, and rank the items that will really "
        "hold up the project by P(late) and expected slip beyond float. Each suggested action carries P(late) "
        "after taking it (what-if). Pass a level_bids Envelope as `leveling` and its package tag as "
        "`leveling_tag` to use the recommended bidder's lead time and test the other acceptable bidders. "
        "Flags records that exist in only one system."
    ),
)
def assess_delivery_risk(schedule_path: str, procurement_log_path: str, as_of: str | None = None,
                         leveling: dict[str, Any] | None = None, leveling_tag: str | None = None,
                         receiving_buffer_days: int = 14) -> dict[str, Any]:
    return api.run_delivery_risk(schedule_path, procurement_log_path, as_of, leveling, leveling_tag,
                                 receiving_buffer_days)


@server.tool(
    title="Check interfaces between packages",
    description=(
        "Check that packages bought from different sellers work together. packages: [{tag, kind, docs}] where kind is "
        "transformer, switchboard, panelboard, switchgear, generator, ats, ups, chiller or other and docs are the "
        "package's submittal files. links: [[source_tag, load_tag], ...] in the direction power flows. The model "
        "lists each package's ratings with verbatim quotes; code verifies every quote and then checks, with the "
        "arithmetic shown: fault duty (worst-case fault current from the transformer's lowest impedance in tolerance "
        "or the generator's X\"d, against each package's short-circuit or withstand rating), voltage/phase/frequency "
        "match, capacity, transformer secondary protection (NEC 450.3(B)), bus vs main, and ground-fault protection "
        "(NEC 230.95). Each check is pass / investigate / fail / indeterminate. utility_fault_mva: the utility's "
        "available fault at the transformer primary (default: infinite source, worst case). ratings: reuse a previous "
        "result's ratings to re-check a changed link without reading again. Screens, not a short-circuit study."
    ),
)
def check_interfaces(packages: list[dict[str, Any]], links: list[list[str]], utility_fault_mva: float | None = None,
                     motor_contribution_a: float | None = None,
                     ratings: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return api.run_interface_check(packages, links, utility_fault_mva, motor_contribution_a, ratings)


@server.tool(
    title="Find equivalent products",
    description=(
        "When a specified or offered product is late or unavailable, find equivalents from other manufacturers. "
        "Searches the web (or, in offline mode or with `library`, a local folder of data sheets), keeps only pages "
        "that are a manufacturer's data sheet, and checks each one against the spec's Part 2 product lines exactly as "
        "a submittal is checked: every quote verified on the page, every number re-checked with units. Returns "
        "candidates ranked likely_equivalent / unconfirmed / falls_short, each with the lines it meets, the lines it "
        "falls short on and the lines its data sheet does not show. item: what is needed, e.g. '4000 A 480 V "
        "switchboard'. unavailable: the late product. exclude_makers: manufacturers to leave out. requirements: reuse "
        "extract_spec_requirements output to skip extraction. Always needs_human: a substitution needs the engineer "
        "of record's approval."
    ),
)
def find_equivalent_products(spec_path: str, item: str, unavailable: str = "", exclude_makers: list[str] | None = None,
                             requirements: list[dict[str, Any]] | None = None, max_candidates: int = 3,
                             library: str | None = None) -> dict[str, Any]:
    return api.run_product_discovery(spec_path, item, unavailable, exclude_makers, requirements, max_candidates,
                                     library)


@server.tool(
    title="Find new suppliers",
    description=(
        "Widen the supplier or subcontractor pool beyond the team's contact list using public information. Searches "
        "the web (or, in offline mode or with `library`, a local folder of directories and company pages), downloads "
        "each page, and lists the companies shown doing the trade, each with quotes for its name, capability, "
        "location and every must-have (e.g. 'UL 891'), all checked against the page text; unconfirmed companies are "
        "dropped and listed. Ranked by must-haves met, region confirmed and number of independent pages. exclude: "
        "companies already known (e.g. current bidders). Each company comes with the next step (pre-qualification); "
        "always needs_human: a person decides whom to contact."
    ),
)
def find_new_suppliers(trade: str, region: str = "", must_have: list[str] | None = None,
                       exclude: list[str] | None = None, max_pages: int = 6, max_vendors: int = 10,
                       library: str | None = None) -> dict[str, Any]:
    return api.run_vendor_discovery(trade, region, must_have, exclude, max_pages, max_vendors, library)


@server.tool(
    title="Compare submittal revisions",
    description=(
        "What changed between revision A and revision B of one seller's submittal, with no model call. old/new: the "
        "two compliance runs (run_id or Envelope JSON path): each requirement is resolved / regressed / changed / "
        "value_changed / unchanged / new / dropped. old_submittals/new_submittals: the two revisions' documents: a "
        "line diff with pages, possible product substitutions (manufacturer, model or catalogue number changed) and "
        "revision A's verified evidence that revision B no longer contains. Reviewer sign-offs on revision A carry "
        "forward only where nothing changed; the rest are listed to review again. Give either pair or both."
    ),
)
def compare_submittal_revisions(old: str | None = None, new: str | None = None,
                                old_submittals: list[str] | None = None,
                                new_submittals: list[str] | None = None) -> dict[str, Any]:
    return api.run_compare_revisions(old, new, old_submittals, new_submittals)


@server.tool(
    title="Record a reviewer's decision",
    description=(
        "Record what a named PERSON decided about one finding of a saved compliance or prequalification run "
        "(run_id from that run's result). action 'accept': the model's status stands (not allowed when the model said "
        "needs_review). action 'override': status is the person's final status (compliance: complies / deviates / "
        "missing; prequal: meets / fails / missing / expires_early) and reason is required. Only call this with a "
        "decision a person actually made and the name they gave; never decide on their behalf. Decisions are "
        "appended to an audit log and never rewritten. With no item, returns what is still open. Returns the "
        "reviewed state: final status per finding, open items, and (compliance) the final recommendation."
    ),
)
def record_review_decision(run_id: str, item: str | None = None, reviewer: str = "", action: str = "",
                           status: str | None = None, reason: str = "") -> dict[str, Any]:
    return api.run_review(run_id, item, reviewer, action, status, reason)


@server.tool(
    title="Export a review to Excel",
    description=(
        "Write a saved compliance or prequalification run to an .xlsx workbook: a Summary sheet, a Findings sheet "
        "(the requirement, the seller's value, the model's status, confidence, the verified quote and page, the "
        "reviewer, decision, final status and reason side by side) and the full Decision log."
    ),
)
def export_review_xlsx(run_id: str, out_path: str) -> dict[str, Any]:
    return api.run_export_review(run_id, out_path)


def main() -> None:
    from .offline import enforce_if_offline

    enforce_if_offline()
    server.run("streamable-http" if "--http" in sys.argv else "stdio")


if __name__ == "__main__":
    main()

"""Product discovery specialist: when the specified (or offered) product is late or unavailable, find true equivalents
from other manufacturers and explain, spec line by spec line, why each one matches or falls short.

Pipeline (model reads, code verifies):
  1. QUERIES  - the model writes a few search queries from the item and its key spec values.
  2. SEARCH   - the web (or, offline, the local library) returns result links; code downloads each page itself.
  3. IDENTIFY - the model says whose product a page describes, quoting the page; code checks the quote is really on
                the page and drops pages that are not a product data sheet, the unavailable maker, or a repeat.
  4. CHECK    - each candidate's data sheet goes through the same compliance check as a seller's submittal, against
                the spec's Part 2 (product) requirements: every quote verified, every number re-checked with units.
  5. RANK     - code sorts candidates: likely equivalent (no critical gap), unconfirmed (the data sheet is silent on
                a critical line: ask the maker), falls short (a critical line deviates).

A substitution always needs the engineer of record's approval, so the result always asks for a person.
"""

from __future__ import annotations

import re
import time
from pydantic import BaseModel, Field

from ..grounding import normalize, verify_quote
from ..ingest import Document
from ..llm import LLM, LLMRefusal
from ..schemas import ComplianceStatus, Envelope, Requirement, RunMeta, Source
from ..web import Searcher, doc_entry, search_cost, site_of
from . import compliance

SPECIALIST = "product_discovery"
MAX_FETCH_FACTOR = 3  # fetch at most this many pages per candidate wanted


class _Queries(BaseModel):
    queries: list[str] = Field(description="2 to 4 short web search queries that would find manufacturers' product "
                                           "data sheets for equivalent products")


class _Identity(BaseModel):
    is_product_data: bool = Field(description="True only if the page is a manufacturer's product data sheet or "
                                              "catalogue page for a product of the type asked for")
    manufacturer: str = Field(default="", description="Manufacturer's name as written on the page")
    product: str = Field(default="", description="Product line / model as written on the page")
    quote: str = Field(default="", description="Verbatim text from the page that names the manufacturer or product")
    page: int = 1
    why_not: str = Field(default="", description="When is_product_data is false: why, in a few words")


QUERY_SYSTEM = """You help a construction procurement team find substitute products.
Write 2 to 4 short search queries that would find manufacturers' product data sheets for products equivalent to the
item described, using its type and its most important ratings. Do not include the unavailable manufacturer's name."""

IDENTIFY_SYSTEM = """You read one web page or document. Say whether it is a manufacturer's product data sheet or catalogue
page for a product of the type asked for, and if so whose product it is. Copy `quote` exactly from the page (it must
contain the manufacturer or product name) and give the page number from the <page n=...> tag. Do not guess: if the page
is a list, a news story, a shop page without technical data, or a different kind of product, set is_product_data false."""


def product_requirements(requirements: list[Requirement]) -> list[Requirement]:
    """The spec's product lines (CSI Part 2, paragraphs 2.x): submittal paperwork, warranty and site work are not
    something a data sheet can show. Falls back to every technical requirement if the spec has no Part 2 numbering."""
    tech = [r for r in requirements if r.group == "technical"]
    part2 = [r for r in tech if re.match(r"^\s*2\.", r.section or "")]
    return part2 or tech


def _maker_key(name: str) -> str:
    n = normalize(name)
    n = re.sub(r"\b(inc|llc|ltd|co|corp|corporation|company|gmbh|s\.?a|plc|group|mfg|manufacturing)\b\.?", " ", n)
    return re.sub(r"[^a-z0-9]+", "", n)


def _same_maker(a: str, b: str) -> bool:
    ka, kb = _maker_key(a), _maker_key(b)
    return bool(ka and kb) and (ka in kb or kb in ka)


VERDICTS = {
    "likely_equivalent": "Likely equivalent: every critical spec line is met on the data sheet.",
    "unconfirmed": "Unconfirmed: the data sheet is silent or unclear on a critical line; ask the manufacturer before "
                   "relying on it.",
    "falls_short": "Falls short: a critical spec line deviates.",
}
ORDER = {"likely_equivalent": 0, "unconfirmed": 1, "falls_short": 2}


def _candidate(maker: str, product: str, hit_url: str, doc: Document, ident_src: Source, env: dict) -> dict:
    rep = env["result"]
    findings = rep.get("findings", [])

    def line(f: dict) -> dict:
        r = f["requirement"]
        return {"req_id": r["req_id"], "attribute": r["attribute"], "required": f"{r['operator']} {r.get('value') or ''}".strip(),
                "offered": f.get("submitted_value"), "status": f["status"], "critical": r["critical"],
                "why": f.get("explanation", ""), "evidence": f.get("evidence", [])}

    short = [line(f) for f in findings if f["status"] == ComplianceStatus.DEVIATES.value]
    silent = [line(f) for f in findings if f["status"] == ComplianceStatus.MISSING.value]
    check = [line(f) for f in findings if f["status"] == ComplianceStatus.NEEDS_REVIEW.value]
    matches = [f["requirement"]["req_id"] for f in findings if f["status"] == ComplianceStatus.COMPLIES.value]
    if any(x["critical"] for x in short):
        verdict = "falls_short"
    elif any(x["critical"] for x in silent + check):
        verdict = "unconfirmed"
    else:
        verdict = "likely_equivalent"
    return {
        "manufacturer": maker, "product": product, "url": hit_url, "site": site_of(hit_url), "doc_id": doc.doc_id,
        "doc_title": doc.title, "verdict": verdict, "verdict_text": VERDICTS[verdict],
        "counts": {"meets": len(matches), "falls_short": len(short), "not_shown": len(silent), "to_check": len(check),
                   "of": len(findings)},
        "falls_short": short, "not_shown": silent, "to_check": check, "matches": matches, "confidence": env.get("confidence", 0.0),
        "identity": ident_src.model_dump(mode="json"), "compliance": rep,
    }


def discover_products(
    spec: Document,
    requirements: list[Requirement],
    llm: LLM,
    searcher: Searcher,
    *,
    item: str,
    unavailable: str = "",
    exclude_makers: list[str] | None = None,
    max_candidates: int = 3,
    package: str = "",
) -> Envelope:
    t0 = time.perf_counter()
    mark = llm.usage.mark()
    s_before = searcher.usage.searches
    reqs = product_requirements(requirements)
    exclude = [m for m in (exclude_makers or []) if m.strip()]
    skipped: list[dict] = []
    candidates: list[dict] = []
    reasons: list[str] = []
    queries: list[str] = []
    documents: list[dict] = []

    def meta() -> RunMeta:
        u = llm.usage.since(mark)
        model = getattr(searcher, "model", u.model)
        extra = search_cost(searcher.usage, model) if hasattr(searcher, "client") else 0.0
        return RunMeta(model=u.model, input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                       cost_usd=round(u.cost_usd + extra, 4), latency_s=round(time.perf_counter() - t0, 2),
                       llm_calls=u.calls, web_searches=searcher.usage.searches - s_before)

    key_lines = "\n".join(f"- {r.attribute}: {r.operator} {r.value or ''}".rstrip()
                          for r in reqs if r.critical and r.operator in (">=", "<=", "==", "in"))[:3000]
    try:
        q = llm.parse(system=QUERY_SYSTEM, task="product_queries", schema=_Queries, user=(
            f"Item: {item}\nUnavailable product: {unavailable or 'not given'}\nKey ratings:\n{key_lines}"))
        queries = [x.strip() for x in q.queries if x.strip()][:4] or [item]

        hits, seen = [], set()
        for query in queries:
            for h in searcher.search(query, max_results=5):
                if h.url not in seen:
                    seen.add(h.url)
                    hits.append(h)

        fetched = 0
        for h in hits:
            if len(candidates) >= max_candidates or fetched >= max_candidates * MAX_FETCH_FACTOR:
                break
            fetched += 1
            doc_id = f"cand_{fetched}_{re.sub(r'[^a-z0-9]+', '_', site_of(h.url).lower())[:40].strip('_')}"
            try:
                doc = searcher.fetch(h, doc_id)
            except Exception as e:  # noqa: BLE001 - any download or parse failure just skips that page
                skipped.append({"url": h.url, "reason": f"could not read the page ({e})"})
                continue
            documents.append(doc_entry(doc, h.url))
            ident = llm.parse(system=IDENTIFY_SYSTEM, schema=_Identity, task=f"identify_{doc_id}", user=(
                f"Product type asked for: {item}\n\n" + doc.render(max_chars=400_000)))
            if not ident.is_product_data:
                skipped.append({"url": h.url, "reason": f"not a product data sheet: {ident.why_not or 'per the model'}"})
                continue
            g = verify_quote(doc, ident.quote, ident.page)
            names = normalize(ident.quote)
            if not g.found or not (normalize(ident.manufacturer) in names or normalize(ident.product) in names):
                skipped.append({"url": h.url, "reason": "the manufacturer could not be confirmed from the page text"})
                continue
            if any(_same_maker(ident.manufacturer, m) for m in exclude):
                skipped.append({"url": h.url, "reason": f"{ident.manufacturer} is the unavailable manufacturer"})
                continue
            if any(_same_maker(ident.manufacturer, c["manufacturer"]) and
                   normalize(ident.product) == normalize(c["product"]) for c in candidates):
                skipped.append({"url": h.url, "reason": "same product as an earlier result"})
                continue
            src = Source(doc_id=doc.doc_id, doc_title=doc.title, page=g.page, url=None if h.url.startswith("library:")
                         else h.url, quote=ident.quote, verified=True)
            env = compliance.check_compliance(spec, [doc], llm, vendor=f"{ident.manufacturer} {ident.product}".strip(),
                                              package=package, requirements=reqs).model_dump(mode="json")
            if "error" in env["result"]:
                skipped.append({"url": h.url, "reason": env["result"]["error"]})
                continue
            candidates.append(_candidate(ident.manufacturer, ident.product, h.url, doc, src, env))
    except LLMRefusal as e:
        return Envelope(specialist=SPECIALIST, result={"error": str(e)}, confidence=0.0, needs_human=True,
                        human_review_reasons=[str(e)], meta=meta())

    candidates.sort(key=lambda c: (ORDER[c["verdict"]], -c["counts"]["meets"], -c["confidence"]))
    for i, c in enumerate(candidates, 1):
        c["rank"] = i

    best = candidates[0] if candidates else None
    if not candidates:
        reasons.append("No equivalent product could be confirmed from the pages found; widen the search or ask "
                       "manufacturers directly.")
    elif best["verdict"] != "likely_equivalent":
        reasons.append(f"No candidate meets every critical line on paper; best is {best['manufacturer']} "
                       f"{best['product']} ({best['verdict'].replace('_', ' ')}).")
    reasons.append("A substitution needs the engineer of record's approval (substitution request per Division 01) "
                   "before it is offered to the owner or ordered.")

    sources = [Source.model_validate(c["identity"]) for c in candidates]
    sources += [Source.model_validate(e) for c in candidates for x in c["falls_short"] + c["to_check"]
                for e in x["evidence"] if e.get("verified")]
    conf = round(sum(c["confidence"] for c in candidates) / len(candidates), 2) if candidates else 0.0
    result = {
        "item": item, "unavailable": unavailable, "excluded_makers": exclude, "searched_in": searcher.name,
        "queries": queries, "requirements_checked": [r.req_id for r in reqs], "candidates": candidates,
        "skipped": skipped, "documents": documents, "recommendation": (
            f"Ask {best['manufacturer']} for a formal quote and lead time on {best['product']}, then file a "
            "substitution request." if best and best["verdict"] == "likely_equivalent" else
            f"Ask {best['manufacturer']} to confirm the lines its data sheet does not show." if best else
            "No candidate yet."),
    }
    return Envelope(specialist=SPECIALIST, result=result, sources=sources, confidence=conf, needs_human=True,
                    human_review_reasons=reasons, meta=meta())


def summary_line(c: dict) -> str:
    n = c["counts"]
    return (f"{c['manufacturer']} {c['product']}: {n['meets']}/{n['of']} met, {n['falls_short']} short, "
            f"{n['not_shown']} not shown, {n['to_check']} to check")


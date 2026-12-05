"""Vendor and subcontractor discovery specialist: widen the supplier pool beyond someone's contact list, using public
information, and rank real companies with a source for every claim.

Pipeline (model reads, code verifies):
  1. QUERIES - the model writes a few search queries for the trade and region.
  2. SEARCH  - the web (or, offline, the local library) returns result links; code downloads each page itself.
  3. READ    - the model lists the companies the pages show doing this kind of work, quoting the page for the
               company's name, what it does, where it is and any must-have the buyer asked for.
  4. VERIFY  - code checks every quote is really on the page; a company whose name or capability quote cannot be
               found is dropped (listed, with the reason). Region and must-haves count only when a verified quote
               contains them. The same company found on several pages is merged, and each page adds a source.
  5. RANK    - by verified must-haves met, region confirmed, then how many independent pages back the company.

Public pages show a company exists and does the work; they cannot show insurance, bonding or safety. So every
company found comes with the next step: send the pre-qualification questionnaire, and a person decides whom to invite.
"""

from __future__ import annotations

import re
import time
from typing import Optional

from pydantic import BaseModel, Field

from ..grounding import normalize, verify_quote
from ..ingest import Document
from ..llm import LLM, LLMRefusal
from ..schemas import Envelope, RunMeta, Source
from ..web import Searcher, doc_entry, search_cost, site_of
from .product_discovery import _maker_key, _same_maker

SPECIALIST = "vendor_discovery"
BATCH_CHARS = 150_000


class _Queries(BaseModel):
    queries: list[str] = Field(description="2 to 4 short web search queries")


class _Claim(BaseModel):
    term: str = Field(description="The must-have this quote shows, exactly as the buyer wrote it")
    quote: str = Field(description="Verbatim text from the page")


class _Company(BaseModel):
    name: str = Field(description="Company name as written on the page")
    doc_id: str = Field(description="doc_id of the page it is on")
    page: int = 1
    name_quote: str = Field(description="Verbatim text from the page containing the company name")
    capability: str = Field(description="What the company does that is relevant to the trade, in a few plain words")
    capability_quote: str = Field(description="Verbatim text from the page showing that capability")
    location: Optional[str] = None
    location_quote: Optional[str] = Field(default=None, description="Verbatim text from the page giving its location")
    website: Optional[str] = Field(default=None, description="The company's website only if it is written on the page")
    must_have: list[_Claim] = Field(default_factory=list, description="One entry per must-have the page shows")


class _Companies(BaseModel):
    companies: list[_Company]


QUERY_SYSTEM = """You help a construction procurement team find new suppliers and subcontractors.
Write 2 to 4 short web search queries that would find companies doing the trade in the region: manufacturers,
distributors, contractor directories, trade association member lists. Plain queries, no site: operators."""

READ_SYSTEM = """You read web pages and list the companies they show doing the trade asked for, in or serving the region.
For each company copy the quotes exactly from the page (same words, same numbers), with the doc_id and the page number
from the <page n=...> tag. name_quote must contain the company name. capability_quote must show it does this kind of
work. Fill location and website only from the page. For each must-have the page shows for that company, add an entry
whose quote contains the must-have. List only real companies named on the pages; never add one from memory.
Skip companies the buyer listed as already known."""


def _contains(quote: str | None, term: str) -> bool:
    if not quote or not term.strip():
        return False
    return normalize(term) in normalize(quote)


def discover_vendors(
    llm: LLM,
    searcher: Searcher,
    *,
    trade: str,
    region: str = "",
    must_have: list[str] | None = None,
    exclude: list[str] | None = None,
    max_pages: int = 6,
    max_vendors: int = 10,
) -> Envelope:
    t0 = time.perf_counter()
    mark = llm.usage.mark()
    s_before = searcher.usage.searches
    musts = [m.strip() for m in (must_have or []) if m.strip()]
    known = [x.strip() for x in (exclude or []) if x.strip()]
    skipped: list[dict] = []
    dropped: list[dict] = []
    queries: list[str] = []

    def meta() -> RunMeta:
        u = llm.usage.since(mark)
        extra = search_cost(searcher.usage, getattr(searcher, "model", u.model)) if hasattr(searcher, "client") else 0.0
        return RunMeta(model=u.model, input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                       cost_usd=round(u.cost_usd + extra, 4), latency_s=round(time.perf_counter() - t0, 2),
                       llm_calls=u.calls, web_searches=searcher.usage.searches - s_before)

    try:
        q = llm.parse(system=QUERY_SYSTEM, schema=_Queries, task="vendor_queries", user=(
            f"Trade: {trade}\nRegion: {region or 'any'}\nMust-haves: {', '.join(musts) or 'none'}"))
        queries = [x.strip() for x in q.queries if x.strip()][:4] or [f"{trade} {region}".strip()]

        hits, seen = [], set()
        for query in queries:
            for h in searcher.search(query, max_results=5):
                if h.url not in seen:
                    seen.add(h.url)
                    hits.append(h)

        docs: dict[str, Document] = {}
        urls: dict[str, str] = {}
        for i, h in enumerate(hits[:max_pages], 1):
            doc_id = f"page_{i}_{re.sub(r'[^a-z0-9]+', '_', site_of(h.url).lower())[:40].strip('_')}"
            try:
                docs[doc_id] = searcher.fetch(h, doc_id)
                urls[doc_id] = h.url
            except Exception as e:  # noqa: BLE001 - any download or parse failure just skips that page
                skipped.append({"url": h.url, "reason": f"could not read the page ({e})"})

        batches, cur, size = [], [], 0
        for d in docs.values():
            r = d.render(max_chars=400_000)
            if cur and size + len(r) > BATCH_CHARS:
                batches.append(cur)
                cur, size = [], 0
            cur.append(r)
            size += len(r)
        if cur:
            batches.append(cur)

        found: list[_Company] = []
        for n, b in enumerate(batches, 1):
            out = llm.parse(system=READ_SYSTEM, schema=_Companies, task=f"vendor_read_{n}", user=(
                f"Trade: {trade}\nRegion: {region or 'any'}\nMust-haves: {', '.join(musts) or 'none'}\n"
                f"Already known (skip): {', '.join(known) or 'none'}\n\n" + "\n".join(b)))
            found += out.companies
    except LLMRefusal as e:
        return Envelope(specialist=SPECIALIST, result={"error": str(e)}, confidence=0.0, needs_human=True,
                        human_review_reasons=[str(e)], meta=meta())

    vendors: dict[str, dict] = {}
    for c in found:
        doc = docs.get(c.doc_id)
        if doc is None:
            dropped.append({"name": c.name, "reason": f"cited a page that was not fetched ({c.doc_id})"})
            continue
        if any(_same_maker(c.name, k) for k in known):
            continue
        g_name = verify_quote(doc, c.name_quote, c.page)
        g_cap = verify_quote(doc, c.capability_quote, c.page)
        if not g_name.found or not (_maker_key(c.name) and _maker_key(c.name) in _maker_key(c.name_quote)):
            dropped.append({"name": c.name, "reason": "its name could not be found in the quoted page text"})
            continue
        if not g_cap.found:
            dropped.append({"name": c.name, "reason": "what it does could not be confirmed from the page text"})
            continue
        url = urls[c.doc_id]

        def src(quote: str, page: int | None) -> dict:
            return Source(doc_id=doc.doc_id, doc_title=doc.title, page=page, quote=quote, verified=True,
                          url=None if url.startswith("library:") else url).model_dump(mode="json")

        key = _maker_key(c.name)
        v = vendors.setdefault(key, {"name": c.name, "website": None, "capability": c.capability, "location": None,
                                     "region_confirmed": False, "must_have": {m: False for m in musts},
                                     "pages": [], "evidence": []})
        if url not in v["pages"]:
            v["pages"].append(url)
        v["evidence"] += [src(c.name_quote, g_name.page), src(c.capability_quote, g_cap.page)]
        if c.location_quote:
            g_loc = verify_quote(doc, c.location_quote, c.page)
            if g_loc.found:
                v["location"] = v["location"] or c.location or c.location_quote
                v["evidence"].append(src(c.location_quote, g_loc.page))
                if region and _contains(c.location_quote, region):
                    v["region_confirmed"] = True
        if c.website and normalize(c.website.removeprefix("https://").removeprefix("http://").rstrip("/")) in \
                normalize(" ".join(doc.pages)):
            v["website"] = v["website"] or c.website
        for claim in c.must_have:
            term = next((m for m in musts if normalize(m) == normalize(claim.term)), None)
            if term and _contains(claim.quote, term):
                g = verify_quote(doc, claim.quote, c.page)
                if g.found:
                    v["must_have"][term] = True
                    v["evidence"].append(src(claim.quote, g.page))

    ranked = sorted(vendors.values(), key=lambda v: (-sum(v["must_have"].values()), not v["region_confirmed"],
                                                     -len(v["pages"]), v["name"].lower()))[:max_vendors]
    for i, v in enumerate(ranked, 1):
        v["rank"] = i
        v["sources_count"] = len(v["pages"])
        unmet = [m for m, ok in v["must_have"].items() if not ok]
        gaps = ([f"not shown on the pages: {', '.join(unmet)}"] if unmet else []) + \
               ([f"location not confirmed as {region}"] if region and not v["region_confirmed"] else [])
        v["status"] = "fits" if not gaps else "check"
        v["gaps"] = gaps
        v["next_step"] = ("Send the pre-qualification questionnaire (licence, insurance, bonding, safety record)"
                          + (f" and ask about: {'; '.join(gaps)}" if gaps else "") + ".")

    reasons = ["Public pages show a company exists and does the work; they cannot show insurance, bonding or "
               "safety. Pre-qualify each one before inviting it to bid, and a person decides whom to contact."]
    if not ranked:
        reasons.insert(0, "No company could be confirmed from the pages found; try other search terms or a region.")
    if dropped:
        reasons.append(f"{len(dropped)} compan{'y' if len(dropped) == 1 else 'ies'} the model named could not be "
                       "confirmed from the page text and were left out.")
    sources = [Source.model_validate(e) for v in ranked for e in v["evidence"]]
    fit = sum(v["status"] == "fits" for v in ranked)
    conf = round(0.5 + 0.5 * fit / len(ranked), 2) if ranked else 0.0
    result = {"trade": trade, "region": region, "must_have": musts, "excluded": known, "searched_in": searcher.name,
              "queries": queries, "vendors": ranked, "dropped": dropped, "skipped": skipped,
              "pages_read": len(docs), "documents": [doc_entry(d, urls[i]) for i, d in docs.items()]}
    return Envelope(specialist=SPECIALIST, result=result, sources=sources, confidence=conf, needs_human=True,
                    human_review_reasons=reasons, meta=meta())

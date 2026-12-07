"""Anti-hallucination layer.

The LLM must back every finding with a verbatim quote and a page. This module
checks that the quote really exists in the document. A quote that cannot be
found is never trusted: the finding is downgraded and sent to a human.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .ingest import Document
from .schemas import Source

_REPLACEMENTS = {
    "‘": "'", "’": "'", "“": '"', "”": '"',
    "–": "-", "—": "-", "−": "-", " ": " ",
    "°": " deg ", "≤": "<=", "≥": ">=",
}

MIN_QUOTE_CHARS = 6


def normalize(text: str, keep_line_hyphens: bool = False) -> str:
    """keep_line_hyphens: treat a hyphen at a line break as a real hyphen ("cross-" + "sectional" -> "cross-sectional")
    instead of a soft one ("manufac-" + "turer" -> "manufacturer"). PDFs mix both, so pages are checked both ways."""
    text = unicodedata.normalize("NFKC", text)
    for a, b in _REPLACEMENTS.items():
        text = text.replace(a, b)
    text = re.sub(r"-\s*\n\s*", "-" if keep_line_hyphens else "", text)  # join words split at a line break
    text = re.sub(r"[*_`|#>]", " ", text)  # markdown / table noise
    text = re.sub(r"\s+", " ", text)
    return text.strip().lower()


@dataclass
class GroundingResult:
    found: bool
    page: int | None
    reason: str


def _fragments(quote: str) -> list[str]:
    # The model may elide with "..." - every fragment must appear, in order.
    parts = re.split(r"\.\.\.|…", quote)
    return [normalize(p) for p in parts if normalize(p)]


def _page_contains(page_norm: str, frags: list[str]) -> bool:
    pos = 0
    for f in frags:
        idx = page_norm.find(f, pos)
        if idx < 0:
            return False
        pos = idx + len(f)
    return True


def verify_quote(doc: Document, quote: str | None, page_hint: int | None = None) -> GroundingResult:
    if not quote or len(normalize(quote)) < MIN_QUOTE_CHARS:
        return GroundingResult(False, None, "quote missing or too short to verify")
    frags = _fragments(quote)
    if not frags:
        return GroundingResult(False, None, "quote empty after normalisation")

    order: list[int] = list(range(1, doc.page_count + 1))
    if page_hint and 1 <= page_hint <= doc.page_count:
        order.remove(page_hint)
        order.insert(0, page_hint)

    for pg in order:
        if _text_contains(doc.page_text(pg), frags):
            if page_hint and pg != page_hint:
                return GroundingResult(True, pg, f"found on page {pg}, not cited page {page_hint}; page corrected")
            return GroundingResult(True, pg, "verbatim match")
    # A sentence can start at the foot of one page and end at the top of the next. Join each pair of pages, with the
    # running header and footer lines that repeat on most pages taken out, and cite the page the quote starts on.
    boiler = _running_lines(doc)
    for pg in order:
        if pg + 1 > doc.page_count or not doc.page_text(pg).strip() or not doc.page_text(pg + 1).strip():
            continue
        joined = "\n".join(_drop_lines(doc.page_text(pg), boiler) + _drop_lines(doc.page_text(pg + 1), boiler))
        if _text_contains(joined, frags):
            return GroundingResult(True, pg, f"verbatim match across pages {pg}-{pg + 1}")
    return GroundingResult(False, None, "quote not found anywhere in document")


def _text_contains(text: str, frags: list[str]) -> bool:
    return _page_contains(normalize(text), frags) or _page_contains(normalize(text, keep_line_hyphens=True), frags)


def _line_key(line: str) -> str:
    return re.sub(r"\d+", "#", normalize(line))  # page numbers differ from page to page


def _running_lines(doc: Document) -> set[str]:
    """Lines (page numbers ignored) that appear on at least half the pages, and on 3 or more: headers and footers."""
    pages = [t for t in doc.pages if t.strip()]
    if len(pages) < 3:
        return set()
    counts: dict[str, int] = {}
    for t in pages:
        for k in {_line_key(ln) for ln in t.splitlines() if _line_key(ln)}:
            counts[k] = counts.get(k, 0) + 1
    return {k for k, n in counts.items() if n >= max(3, len(pages) / 2)}


def _drop_lines(text: str, boiler: set[str]) -> list[str]:
    return [ln for ln in text.splitlines() if _line_key(ln) not in boiler]


def line_containing(doc: Document, page: int | None, quote: str | None) -> str | None:
    """The full document line that contains a (verified) quote, e.g. for a price list whose
    label and amount are separated by dot leaders and the model quoted only the label."""
    if not quote or not page:
        return None
    q = normalize(quote)
    if len(q) < MIN_QUOTE_CHARS:
        return None
    for line in doc.page_text(page).splitlines():
        if q in normalize(line):
            return line.strip()
    return None


def ground_source(src: Source, docs: dict[str, Document]) -> tuple[Source, GroundingResult]:
    """Verify a Source in place: sets `verified`, corrects page, fills title."""
    doc = docs.get(src.doc_id)
    if doc is None:
        return src.model_copy(update={"verified": False}), GroundingResult(
            False, None, f"unknown doc_id '{src.doc_id}'"
        )
    res = verify_quote(doc, src.quote, src.page)
    update: dict = {"verified": res.found, "doc_title": src.doc_title or doc.title}
    if res.found:
        update["page"] = res.page
    return src.model_copy(update=update), res

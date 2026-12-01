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


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    for a, b in _REPLACEMENTS.items():
        text = text.replace(a, b)
    text = re.sub(r"-\s*\n\s*", "", text)  # de-hyphenate line breaks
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
        if _page_contains(normalize(doc.page_text(pg)), frags):
            if page_hint and pg != page_hint:
                return GroundingResult(True, pg, f"found on page {pg}, not cited page {page_hint}; page corrected")
            return GroundingResult(True, pg, "verbatim match")
    return GroundingResult(False, None, "quote not found anywhere in document")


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

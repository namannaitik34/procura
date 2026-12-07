"""Load project documents into page-tagged text so every claim can cite a page.

Supported inputs:
  * .pdf             - text layer extracted page by page (pypdf)
  * .md / .txt       - pages separated by a line like `=== PAGE 2 ===` or a form feed

A page range can follow the path: `catalog.pdf#pages=12-20` (or `#pages=5`). Only those pages are read and shown to
the model, and they keep their real page numbers, so every citation still points at the right page of the file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

PAGE_MARKER = re.compile(r"^\s*=+\s*PAGE\s+(\d+)\s*=+\s*$", re.IGNORECASE | re.MULTILINE)
PAGE_RANGE = re.compile(r"#pages=(\d+)(?:-(\d+))?$", re.IGNORECASE)


def split_page_range(path: str | Path) -> tuple[Path, tuple[int, int] | None]:
    """'file.pdf#pages=12-20' -> (Path('file.pdf'), (12, 20)); a path without a range -> (path, None)."""
    s = str(path)
    m = PAGE_RANGE.search(s)
    if not m:
        return Path(s), None
    first = int(m.group(1))
    last = int(m.group(2) or first)
    if first < 1 or last < first:
        raise ValueError(f"Bad page range in {s!r}: pages count from 1 and the range must not run backwards.")
    return Path(s[: m.start()]), (first, last)


@dataclass
class Document:
    doc_id: str
    title: str
    path: str
    pages: list[str] = field(default_factory=list)
    page_range: tuple[int, int] | None = None  # pages outside it are blank and never shown to the model

    @property
    def page_count(self) -> int:
        return len(self.pages)

    def page_text(self, page: int) -> str:
        """1-indexed page access; returns '' if out of range."""
        if 1 <= page <= len(self.pages):
            return self.pages[page - 1]
        return ""

    def render(self, max_chars: int | None = None) -> str:
        """Render for an LLM prompt with explicit page tags it must cite."""
        parts = [f'<document doc_id="{self.doc_id}" title="{self.title}">']
        for i, text in enumerate(self.pages, start=1):
            if self.page_range and not self.page_range[0] <= i <= self.page_range[1]:
                continue
            parts.append(f'<page n="{i}">\n{text.strip()}\n</page>')
        parts.append("</document>")
        out = "\n".join(parts)
        if max_chars is not None and len(out) > max_chars:
            raise ValueError(
                f"Document {self.doc_id} is {len(out)} chars, over the {max_chars} limit. "
                "Split it rather than silently truncating."
            )
        return out


def _split_text_pages(text: str) -> list[str]:
    if "\f" in text:
        return [p for p in text.split("\f")]
    markers = list(PAGE_MARKER.finditer(text))
    if not markers:
        return [text]
    pages: list[str] = []
    # text before the first marker (if any) belongs to page 1
    head = text[: markers[0].start()].strip()
    for i, m in enumerate(markers):
        end = markers[i + 1].start() if i + 1 < len(markers) else len(text)
        body = text[m.end() : end]
        if i == 0 and head:
            body = head + "\n" + body
        pages.append(body.strip("\n"))
    return pages


def _title_from_text(text: str, fallback: str) -> str:
    for line in text.splitlines():
        line = line.strip().lstrip("#").strip()
        if line and not PAGE_MARKER.match(line):
            return line[:120]
    return fallback


def decode_text(data: bytes) -> str:
    """Text files in any language: UTF-8 (with or without BOM), UTF-16, or the older Windows code pages that
    Cyrillic (cp1251) and Western European (cp1252) files are still often saved in."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    # Russian/Ukrainian text is mostly Cyrillic letters; German/French text read the same way gets only a few
    # (its ü, ß, é land on Cyrillic code points), so compare against ALL letters, not just the non-ASCII ones.
    cyr = data.decode("cp1251", errors="replace")
    letters = [c for c in cyr if c.isalpha()]
    if letters and sum("Ѐ" <= c <= "ӿ" for c in letters) / len(letters) > 0.4:
        return cyr
    return data.decode("cp1252", errors="replace")


def load_document(path: str | Path, doc_id: str | None = None) -> Document:
    p, page_range = split_page_range(path)
    if not p.exists():
        raise FileNotFoundError(p)
    doc_id = doc_id or p.stem
    suffix = p.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(p))
        pages = [(pg.extract_text() or "") for pg in reader.pages]
        if not any(t.strip() for t in pages):
            raise ValueError(
                f"{p.name} has no text layer (scanned PDF). OCR it first; Procura will not guess."
            )
        title = _title_from_text(pages[0], p.stem)
    elif suffix in {".md", ".txt"}:
        text = decode_text(p.read_bytes())
        pages = _split_text_pages(text)
        title = _title_from_text(text, p.stem)
    else:
        raise ValueError(f"Unsupported file type: {suffix}")
    if page_range:
        first, last = page_range
        if last > len(pages):
            raise ValueError(f"{p.name} has {len(pages)} pages; the range {first}-{last} runs past the end.")
        # keep real page numbers: blank every page outside the range instead of renumbering
        pages = [t if first <= i <= last else "" for i, t in enumerate(pages, start=1)]
        title = _title_from_text(pages[first - 1], p.stem)  # never quote a page outside the range, even as a title
        if not any(t.strip() for t in pages):
            raise ValueError(f"{p.name} pages {first}-{last} have no text layer. OCR them first; Procura will not guess.")
    return Document(doc_id=doc_id, title=title, path=str(p), pages=pages, page_range=page_range)

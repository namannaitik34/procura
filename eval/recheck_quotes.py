"""Independent re-check of every quote Procura marked as verified.

Procura's grounding layer (procura/grounding.py) decides which quotes are trusted. This script checks that decision
a second time with code that shares nothing with it: its own file reading (pypdf called directly, its own page-marker
parsing), its own text normalisation (letters and digits only), and its own matching. If the two disagree, one of them
has a bug, and the run fails.

For every source with "verified": true in one or more saved results (Envelope JSON):
  * the cited document is found by doc_id (the file name without extension) under --docs
  * the quote must appear on the cited page, or start on it and run onto the next page
  * pieces of a quote elided with "..." must appear in order

    python eval/recheck_quotes.py --docs data/project_alpha --docs data/reference demo/snapshot/*.json
    python eval/recheck_quotes.py --doc spec=data/real/raw/uh_262413/spec.pdf runs/<run>.json

Exit code 0: every verified quote confirmed. 1: at least one disagreement (each one is printed).
Documents that are not under --docs are counted and skipped, not guessed.
"""

from __future__ import annotations

import argparse
import glob
import json
import re
import sys
import unicodedata
from pathlib import Path

MIN_PIECE = 8  # a quote split across a page break: each side must keep at least this many characters


def alnum(text: str) -> str:
    """Lower-case letters and digits only. Punctuation, spaces, hyphens at line breaks, bullets, quote styles and
    markdown all drop out, so the comparison cannot be fooled or broken by them."""
    text = unicodedata.normalize("NFKC", text or "").casefold()
    return "".join(ch for ch in text if ch.isalnum())


def read_pages(path: Path) -> list[str]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader

        return [(p.extract_text() or "") for p in PdfReader(str(path)).pages]
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    if suffix == ".json":
        strings: list[str] = []

        def walk(x):
            if isinstance(x, str):
                strings.append(x)
            elif isinstance(x, dict):
                for v in x.values():
                    walk(v)
            elif isinstance(x, list):
                for v in x:
                    walk(v)

        walk(json.loads(text))
        return ["\n".join(strings)]
    if "\f" in text:
        return text.split("\f")
    parts = re.split(r"(?im)^[ \t]*=+[ \t]*PAGE[ \t]+(\d+)[ \t]*=+[ \t]*\r?$", text)  # \r: files saved on Windows
    if len(parts) == 1:
        return [text]
    pages: dict[int, str] = {}
    for i in range(1, len(parts), 2):
        n = int(parts[i])
        body = parts[i + 1]
        if i == 1:
            body = parts[0] + "\n" + body  # anything before the first marker is on page 1
        pages[n] = pages.get(n, "") + body
    return [pages.get(n, "") for n in range(1, max(pages) + 1)]


def find_in_order(hay: str, pieces: list[str]) -> bool:
    pos = 0
    for p in pieces:
        i = hay.find(p, pos)
        if i < 0:
            return False
        pos = i + len(p)
    return True


def on_page(pages: list[str], page: int, quote: str) -> tuple[bool, str]:
    pieces = [alnum(p) for p in re.split(r"\.\.\.|…", quote)]
    pieces = [p for p in pieces if p]
    if not pieces or page < 1 or page > len(pages):
        return False, f"page {page} is not in the document ({len(pages)} pages)"
    here = alnum(pages[page - 1])
    if find_in_order(here, pieces):
        return True, "on the cited page"
    # starts on the cited page and runs onto the next one (headers and footers may sit between the two parts)
    if page < len(pages):
        nxt = alnum(pages[page])
        whole = "".join(pieces)
        for k in range(MIN_PIECE, len(whole) - MIN_PIECE + 1):
            if here.endswith(whole[:k]) or (whole[:k] in here[-(k + 400):]):
                if whole[k:] in nxt[: len(whole) + 400]:
                    return True, f"runs from page {page} onto page {page + 1}"
    for i, t in enumerate(pages, 1):
        if i != page and find_in_order(alnum(t), pieces):
            return False, f"found on page {i}, not on the cited page {page}"
    return False, "not found in the document"


def sources(x):
    if isinstance(x, dict):
        if "doc_id" in x and "quote" in x and "page" in x:
            yield x
        for v in x.values():
            yield from sources(v)
    elif isinstance(x, list):
        for v in x:
            yield from sources(v)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("results", nargs="+", help="Envelope JSON files (globs allowed)")
    ap.add_argument("--docs", action="append", default=[], help="folder searched for cited documents")
    ap.add_argument("--doc", action="append", default=[], metavar="DOC_ID=PATH",
                    help="name a document explicitly (needed when two files share a name, e.g. spec.pdf)")
    a = ap.parse_args(argv)

    files: dict[str, Path] = {}
    ambiguous: set[str] = set()
    for d in a.docs:
        for p in sorted(Path(d).rglob("*")):
            if p.suffix.lower() in {".pdf", ".md", ".txt", ".json"} and p.is_file():
                if p.stem in files and files[p.stem] != p:
                    ambiguous.add(p.stem)
                files.setdefault(p.stem, p)
    for x in a.doc:
        doc_id, _, path = x.partition("=")
        files[doc_id] = Path(re.sub(r"#pages=.*$", "", path))  # page ranges keep real page numbers: read it all
        ambiguous.discard(doc_id)
    for doc_id in ambiguous:  # never guess which of two same-named files a quote came from
        del files[doc_id]
    cache: dict[str, list[str]] = {}
    seen: set[tuple] = set()
    n_ok = n_missing_doc = 0
    bad: list[str] = []
    paths = [p for pat in a.results for p in (sorted(glob.glob(pat)) or [pat])]
    for rp in paths:
        data = json.loads(Path(rp).read_text(encoding="utf-8"))
        for s in sources(data):
            if s.get("verified") is not True or not s.get("quote"):
                continue
            key = (s["doc_id"], s.get("page"), s["quote"])
            if key in seen:
                continue
            seen.add(key)
            path = files.get(s["doc_id"])
            if path is None:
                n_missing_doc += 1
                continue
            if s["doc_id"] not in cache:
                cache[s["doc_id"]] = read_pages(path)
            pages = cache[s["doc_id"]]
            if s.get("page") is None:  # a source with no page (e.g. a criteria file): anywhere in the document
                ok = any(on_page(pages, i, s["quote"])[0] for i in range(1, len(pages) + 1))
                why = "not found in the document"
            else:
                ok, why = on_page(pages, int(s["page"]), s["quote"])
            if ok:
                n_ok += 1
            else:
                bad.append(f"  {Path(rp).name}: {s['doc_id']} p{s.get('page')}: {why}\n    quote: {s['quote'][:160]!r}")
    total = n_ok + len(bad)
    print(f"Verified quotes re-checked: {total} (distinct), confirmed {n_ok}, disagreements {len(bad)}"
          + (f"; {n_missing_doc} cite documents not found or named twice under --docs (skipped; use --doc)"
             if n_missing_doc else ""))
    if bad:
        print("Disagreements (Procura's grounding said verified; this independent check could not confirm):")
        print("\n".join(bad))
    if total == 0:
        print("Nothing was re-checked: check the --docs folders.")
        return 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

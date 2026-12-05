"""Where the discovery specialists look things up: the public web, or a local library of documents.

Both sides give the same two operations, so a specialist does not care which one it has:

    search(query)  -> [Hit(url, title, snippet)]
    fetch(hit)     -> Document  (page-tagged text, so every claim can be quoted and checked)

* `WebSearch` asks the model's server-side web search tool for result links, then downloads each page itself with the
  same fenced fetcher used for document links (https only, public addresses only, size and time limits). The model
  never supplies the page text it is checked against: code downloads it.
* `LocalLibrary` searches a folder of files (data sheets, supplier directories, catalogues) on this machine. Nothing
  leaves the machine, so it is what private / offline deployment uses.
"""

from __future__ import annotations

import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from .grounding import normalize
from .ingest import Document, load_document

ROOT = Path(__file__).resolve().parents[1]
LIBRARY_DIR = ROOT / "data" / "library"

# USD per search; the server-side web search tool's list price ($10 per 1,000 searches) on top of tokens.
SEARCH_PRICE_USD = 0.01


@dataclass
class Hit:
    url: str
    title: str = ""
    snippet: str = ""


@dataclass
class SearchUsage:
    searches: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    queries: list[str] = field(default_factory=list)


class Searcher(Protocol):
    name: str
    usage: SearchUsage

    def search(self, query: str, max_results: int = 5) -> list[Hit]: ...

    def fetch(self, hit: Hit, doc_id: str) -> Document: ...


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9][a-z0-9.+-]*", normalize(text)) if len(w) > 1]


STOP = {"the", "and", "for", "with", "of", "to", "in", "or", "a", "an", "on", "by", "at", "is", "are", "from",
        "data", "sheet", "datasheet", "product", "products", "equivalent", "alternative", "manufacturer",
        "manufacturers", "supplier", "suppliers", "company", "companies"}


class LocalLibrary:
    """Keyword search over a folder of .md / .txt / .pdf files. Offline: nothing leaves the machine."""

    name = "local library"

    def __init__(self, folder: str | Path):
        self.folder = Path(folder)
        if not self.folder.is_dir():
            raise FileNotFoundError(f"library folder not found: {self.folder}")
        self.usage = SearchUsage()
        self._docs: dict[str, Document] = {}
        for p in sorted(self.folder.rglob("*")):
            if p.suffix.lower() in (".md", ".txt", ".pdf") and p.name.lower() != "readme.md":
                try:
                    self._docs[p.relative_to(self.folder).as_posix()] = load_document(p)
                except (ValueError, OSError):
                    continue

    def search(self, query: str, max_results: int = 5) -> list[Hit]:
        t0 = time.perf_counter()
        self.usage.searches += 1
        self.usage.queries.append(query)
        terms = [w for w in _words(query) if w not in STOP]
        scored = []
        for rel, doc in self._docs.items():
            body = " ".join(_words(" ".join(doc.pages)))
            title = " ".join(_words(doc.title))
            score = sum(body.count(t) + 3 * title.count(t) for t in terms)
            hit_terms = sum(1 for t in terms if t in body)
            if hit_terms:
                scored.append((hit_terms, score, rel, doc))
        scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
        self.usage.seconds += time.perf_counter() - t0
        return [Hit(url=f"library:{rel}", title=doc.title, snippet=" ".join(doc.pages)[:200])
                for _, _, rel, doc in scored[:max_results]]

    def fetch(self, hit: Hit, doc_id: str) -> Document:
        rel = hit.url.removeprefix("library:")
        doc = self._docs.get(rel)
        if doc is None:
            raise FileNotFoundError(f"not in the library: {rel}")
        return Document(doc_id=doc_id, title=doc.title, path=doc.path, pages=list(doc.pages))


class WebSearch:
    """Result links from the model's server-side web search tool; pages downloaded by our own fenced fetcher."""

    name = "web search"

    def __init__(self, model: str | None = None):
        import anthropic

        self.client = anthropic.Anthropic()
        self.model = model or os.getenv("PROCURA_MODEL", "claude-opus-5-5")
        self.usage = SearchUsage()
        self._cache = Path(tempfile.mkdtemp(prefix="procura_web_"))

    def search(self, query: str, max_results: int = 5) -> list[Hit]:
        t0 = time.perf_counter()
        self.usage.queries.append(query)
        messages = [{"role": "user", "content": (
            f"Search the web for: {query}\nRun one search. Then reply with only the word: done")}]
        hits: list[Hit] = []
        for _ in range(3):  # a long server-side turn can pause; continue it a few times at most
            resp = self.client.messages.create(
                model=self.model, max_tokens=4000, messages=messages,
                tools=[{"type": "web_search_20260209", "name": "web_search", "max_uses": 1}],
                output_config={"effort": "low"},
            )
            self.usage.input_tokens += resp.usage.input_tokens
            self.usage.output_tokens += resp.usage.output_tokens
            stu = getattr(resp.usage, "server_tool_use", None)
            self.usage.searches += int(getattr(stu, "web_search_requests", 0) or 0)
            for block in resp.content:
                if block.type == "web_search_tool_result" and isinstance(block.content, list):
                    for r in block.content:
                        url = getattr(r, "url", "")
                        if url.startswith("https://") and all(h.url != url for h in hits):
                            hits.append(Hit(url=url, title=getattr(r, "title", "") or ""))
            if resp.stop_reason != "pause_turn":
                break
            messages = messages + [{"role": "assistant", "content": resp.content}]
        self.usage.seconds += time.perf_counter() - t0
        return hits[:max_results]

    def fetch(self, hit: Hit, doc_id: str) -> Document:
        from .ui.links import fetch_link

        data, name = fetch_link(hit.url, urlsplit(hit.url).netloc or "page")
        path = self._cache / f"{doc_id}{Path(name).suffix}"
        path.write_bytes(data)
        doc = load_document(path, doc_id=doc_id)
        return Document(doc_id=doc_id, title=hit.title or doc.title, path=str(path), pages=doc.pages)


def search_cost(u: SearchUsage, model: str) -> float:
    from .llm import PRICES

    pin, pout = PRICES.get(model, (0.0, 0.0))
    return round(u.searches * SEARCH_PRICE_USD + (u.input_tokens * pin + u.output_tokens * pout) / 1e6, 4)


def default_searcher(library: str | None = None, kind: str = "") -> Searcher:
    """The web, unless offline mode is on or a library folder is given; offline always means the local library.
    kind ('products' / 'vendors') picks that subfolder of the library when it exists."""
    from .offline import is_offline

    if library or is_offline():
        base = Path(library or os.getenv("PROCURA_LIBRARY", LIBRARY_DIR))
        return LocalLibrary(base / kind if kind and (base / kind).is_dir() else base)
    return WebSearch()


def doc_entry(doc: Document, url: str) -> dict:
    """What a viewer needs to show a fetched page again: where the copy is and where it came from."""
    p = Path(doc.path)
    try:
        rel = p.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        rel = str(p)
    return {"doc_id": doc.doc_id, "title": doc.title, "url": url, "path": rel}


def site_of(url: str) -> str:
    return url.removeprefix("library:") if url.startswith("library:") else (urlsplit(url).netloc or url)

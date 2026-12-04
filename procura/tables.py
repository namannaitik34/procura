"""CSV tables where every row carries a Source, so every number can be traced to a row."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .schemas import Source


@dataclass
class Row:
    data: dict[str, str]
    source: Source

    def get(self, key: str) -> str:
        return (self.data.get(key) or "").strip()

    def date(self, key: str) -> date | None:
        return parse_date(self.get(key))


def parse_date(v: str) -> date | None:
    """2026-12-15 (ISO), 15.12.2026 (German/Russian/Ukrainian), 15/12/2026 (French/Spanish/Italian/UK)."""
    v = (v or "").strip()
    if not v:
        return None
    try:
        return date.fromisoformat(v)
    except ValueError:
        pass
    m = re.fullmatch(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", v)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    raise ValueError(f"unrecognised date '{v}': use 2026-12-15 or 15.12.2026")


def read_csv(path: str | Path) -> tuple[list[str], list[list[str]]]:
    """(header, rows) of a CSV in any encoding, separated by commas, semicolons (European Excel) or tabs."""
    from .ingest import decode_text

    text = decode_text(Path(path).read_bytes())
    first = text.splitlines()[0] if text.strip() else ""
    delim = max([",", ";", "\t"], key=first.count) if first else ","
    rows = list(csv.reader(text.splitlines(), delimiter=delim))
    if not rows:
        return [], []
    return [h.strip() for h in rows[0]], [r for r in rows[1:] if any(c.strip() for c in r)]


def load_table(path: str | Path, doc_id: str | None = None) -> list[Row]:
    p = Path(path)
    doc_id = doc_id or p.stem
    header, body = read_csv(p)
    rows: list[Row] = []
    for i, values in enumerate(body, start=2):  # row 1 is the header, as a spreadsheet shows it
        rec = dict(zip(header, values))
        quote = ", ".join(f"{k}={v}" for k, v in rec.items() if v)
        rows.append(Row(rec, Source(doc_id=doc_id, doc_title=p.name, row=i, quote=quote, verified=True)))
    return rows


def norm_tag(tag: str) -> str:
    """'MSB-1', 'MSB 1', 'msb1' -> 'MSB1' so records from different systems link."""
    return re.sub(r"[^A-Z0-9]", "", (tag or "").upper())

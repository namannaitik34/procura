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
        v = self.get(key)
        return date.fromisoformat(v) if v else None


def load_table(path: str | Path, doc_id: str | None = None) -> list[Row]:
    p = Path(path)
    doc_id = doc_id or p.stem
    rows: list[Row] = []
    with open(p, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for i, rec in enumerate(reader, start=2):  # row 1 is the header, as a spreadsheet shows it
            quote = ", ".join(f"{k}={v}" for k, v in rec.items() if v)
            rows.append(Row(rec, Source(doc_id=doc_id, doc_title=p.name, row=i, quote=quote, verified=True)))
    return rows


def norm_tag(tag: str) -> str:
    """'MSB-1', 'MSB 1', 'msb1' -> 'MSB1' so records from different systems link."""
    return re.sub(r"[^A-Z0-9]", "", (tag or "").upper())

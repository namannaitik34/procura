"""Uploaded projects for the demo UI: the engineer brings the spec (and optionally a scope checklist, schedule and
procurement log), each seller brings a submittal and optionally a bid.

Files are saved under <repo>/uploads/<project_id>/ with names chosen here, never the uploaded file name, so an
upload can't write anywhere else. Every document is opened with the same loader the specialists use before it is
accepted, so a scanned PDF with no text layer is refused at upload time with a clear message.
"""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
import uuid
from datetime import date
from pathlib import Path

from ..ingest import load_document

REPO = Path(__file__).resolve().parents[2]
MAX_BYTES = 20 * 1024 * 1024
DOC_TYPES = {".pdf", ".md", ".txt"}
CHECKLIST_TYPES = {".json", ".csv", ".txt"}
TABLE_TYPES = {".csv"}
SCHEDULE_COLS = {"equipment_tag", "start", "total_float_days"}
LOG_COLS = {"tag", "po_status", "submittal_status", "quoted_lead_time"}
MIN_TEXT_CHARS = 40


class UploadError(ValueError):
    """Shown to the person who uploaded, as is."""


def slug(text: str, fallback: str = "item", max_len: int = 20) -> str:
    # Kept short on purpose: Windows refuses paths over 260 characters, and a repo can already sit deep.
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:max_len].strip("_")
    return s or fallback


def save_file(data: bytes, filename: str, dest_stem: Path, allowed: set[str], label: str) -> Path:
    ext = Path(filename or "").suffix.lower()
    if ext not in allowed:
        raise UploadError(f"{label}: '{filename or 'no file'}' is not accepted. Use {', '.join(sorted(allowed))}.")
    if not data:
        raise UploadError(f"{label}: the file is empty.")
    if len(data) > MAX_BYTES:
        raise UploadError(f"{label}: the file is over {MAX_BYTES // (1024 * 1024)} MB.")
    path = dest_stem.with_suffix(ext)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except OSError as e:
        raise UploadError(f"{label}: could not save the file ({e.strerror or e}). If the project folder sits very "
                          f"deep, move it to a shorter path such as C:\\procura.") from e
    return path


def check_document(path: Path, label: str) -> None:
    """Open it exactly as the specialists will. Refuse it now rather than fail later in a paid run."""
    try:
        doc = load_document(path)
    except Exception as e:  # noqa: BLE001 - any loader failure is the uploader's to fix
        path.unlink(missing_ok=True)
        raise UploadError(f"{label}: could not read the text ({e}). Scanned PDFs need OCR first.") from e
    if sum(len(p.strip()) for p in doc.pages) < MIN_TEXT_CHARS:
        path.unlink(missing_ok=True)
        raise UploadError(f"{label}: almost no text found. If it is a scanned PDF, run OCR on it first.")


def check_table(path: Path, needed: set[str], label: str) -> None:
    try:
        head = next(csv.reader(io.StringIO(path.read_text(encoding="utf-8-sig"))), [])
    except Exception as e:  # noqa: BLE001
        path.unlink(missing_ok=True)
        raise UploadError(f"{label}: could not read it as CSV ({e}).") from e
    missing = needed - {h.strip().lower() for h in head}
    if missing:
        path.unlink(missing_ok=True)
        raise UploadError(f"{label}: missing column(s) {', '.join(sorted(missing))}. "
                          f"See data/project_alpha for the expected layout.")


def _money(text: str) -> float | None:
    digits = re.sub(r"[^0-9.]", "", text or "")
    try:
        return float(digits) if digits else None
    except ValueError:
        return None


def checklist_items(data: bytes, filename: str) -> list[dict]:
    """Scope checklist from what an estimator actually has: the JSON format, a CSV with a description column
    (allowance optional), or plain text with one item per line ("Freight to site | 20000")."""
    ext = Path(filename).suffix.lower()
    text = data.decode("utf-8-sig", errors="replace")
    items: list[dict] = []
    if ext == ".json":
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as e:
            raise UploadError(f"Scope checklist: not valid JSON ({e.msg}, line {e.lineno}).") from e
        raw_items = raw.get("items") if isinstance(raw, dict) else raw
        if not isinstance(raw_items, list):
            raise UploadError('Scope checklist: JSON needs an "items" list.')
        for it in raw_items:
            if isinstance(it, dict) and it.get("description"):
                items.append({"scope_id": it.get("scope_id"), "description": str(it["description"]),
                              "allowance_usd": it.get("allowance_usd")})
    elif ext == ".csv":
        rows = list(csv.DictReader(io.StringIO(text)))
        for r in rows:
            r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
            desc = r.get("description") or r.get("item") or r.get("scope")
            if desc:
                items.append({"scope_id": r.get("scope_id") or None, "description": desc,
                              "allowance_usd": _money(r.get("allowance_usd") or r.get("allowance") or "")})
        if rows and not items:
            raise UploadError("Scope checklist: the CSV needs a 'description' column.")
    else:
        for line in text.splitlines():
            line = line.strip().lstrip("-*•").strip()
            if not line:
                continue
            desc, _, amt = line.partition("|")
            items.append({"scope_id": None, "description": desc.strip(), "allowance_usd": _money(amt)})
    if not items:
        raise UploadError("Scope checklist: no items found.")
    out = []
    for i, it in enumerate(items, 1):
        sid = str(it["scope_id"] or f"S{i}")
        row = {"scope_id": sid, "description": it["description"], "allowance_usd": it["allowance_usd"]}
        if it["allowance_usd"] is not None:
            row["allowance_source"] = "Allowance uploaded by the engineer"
        out.append(row)
    if len({r["scope_id"] for r in out}) != len(out):
        raise UploadError("Scope checklist: scope_id values must be unique.")
    return out


class UploadStore:
    def __init__(self, root: Path):
        self.root = root           # the repo root; project paths are stored relative to it
        self.base = root / "uploads"

    def _rel(self, p: Path) -> str:
        """Relative to the repo when stored there (the normal case), absolute otherwise (tests)."""
        try:
            return p.relative_to(REPO).as_posix()
        except ValueError:
            return p.resolve().as_posix()

    def create_project(self, *, name: str, package: str, spec: tuple[bytes, str],
                       checklist: tuple[bytes, str] | None = None, schedule: tuple[bytes, str] | None = None,
                       log: tuple[bytes, str] | None = None, equipment_tag: str = "") -> dict:
        name, package = name.strip()[:120], package.strip()[:160]
        if not name:
            raise UploadError("Project name is required.")
        if bool(schedule) != bool(log):
            raise UploadError("Delivery risk needs both the schedule and the procurement log, or neither.")
        pid = f"{slug(name, 'project', 16)}_{uuid.uuid4().hex[:6]}"
        d = self.base / pid
        try:
            sp = save_file(*spec, d / "spec", DOC_TYPES, "Spec")
            check_document(sp, "Spec")
            project = {"name": name, "package": package or name, "as_of": date.today().isoformat(),
                       "source": "upload", "project_id": pid, "spec": self._rel(sp), "vendors": []}
            if checklist:
                items = checklist_items(*checklist)
                cp = d / "scope_checklist.json"
                cp.write_text(json.dumps({"package": project["package"], "items": items}, indent=2), encoding="utf-8")
                project["checklist"] = self._rel(cp)
            if schedule and log:
                sch = save_file(*schedule, d / "schedule", TABLE_TYPES, "Schedule")
                check_table(sch, SCHEDULE_COLS, "Schedule")
                lg = save_file(*log, d / "procurement_log", TABLE_TYPES, "Procurement log")
                check_table(lg, LOG_COLS, "Procurement log")
                project["schedule"], project["procurement_log"] = self._rel(sch), self._rel(lg)
                if equipment_tag.strip():
                    project["leveling_tag"] = equipment_tag.strip()[:40]
        except Exception:
            shutil.rmtree(d, ignore_errors=True)
            raise
        self.save(project)
        return project

    def add_vendor(self, project: dict, *, name: str, submittal: tuple[bytes, str],
                   bid: tuple[bytes, str] | None = None) -> dict:
        if project.get("source") != "upload":
            raise UploadError("Create your own project first; the demo project's sellers are fixed.")
        name = name.strip()[:120]
        if not name:
            raise UploadError("Seller name is required.")
        if len(project["vendors"]) >= 6:
            raise UploadError("Up to 6 sellers per project.")
        base = slug(name, "seller")
        taken = {v["vendor_id"] for v in project["vendors"]}
        vid, n = base, 2
        while vid in taken:
            vid, n = f"{base}_{n}", n + 1
        d = self.base / project["project_id"]
        saved: list[Path] = []
        try:
            sp = save_file(*submittal, d / f"{vid}_sub", DOC_TYPES, f"{name} submittal")
            saved.append(sp)
            check_document(sp, f"{name} submittal")
            v = {"vendor_id": vid, "name": name, "submittal": self._rel(sp)}
            if bid:
                bp = save_file(*bid, d / f"{vid}_bid", DOC_TYPES, f"{name} bid")
                saved.append(bp)
                check_document(bp, f"{name} bid")
                v["bid"] = self._rel(bp)
        except Exception:
            for p in saved:
                p.unlink(missing_ok=True)
            raise
        project["vendors"].append(v)
        self.save(project)
        return v

    def remove_vendor(self, project: dict, vendor_id: str) -> None:
        v = next((x for x in project["vendors"] if x["vendor_id"] == vendor_id), None)
        if v is None or project.get("source") != "upload":
            raise UploadError("Unknown seller.")
        for key in ("submittal", "bid"):
            if v.get(key):
                (REPO / v[key]).unlink(missing_ok=True)  # absolute paths stay absolute under "/"
        project["vendors"].remove(v)
        self.save(project)

    def save(self, project: dict) -> None:
        p = self.base / project["project_id"] / "project.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(project, indent=2), encoding="utf-8")

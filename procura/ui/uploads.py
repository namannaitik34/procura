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

from ..ingest import decode_text, load_document
from ..tables import read_csv
from ..units import _NUM, guess_decimal, to_float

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


_GENERIC_WORDS = {"bidder", "seller", "vendor", "supplier", "company", "llc", "ltd", "limited", "inc", "gmbh", "corp",
                  "group", "the", "and", "tov", "тов", "ооо", "фоп", "private", "entrepreneur", "individual", "power",
                  "systems", "electric", "energy", "technical", "service", "centre", "center"}


def name_mismatch(name: str, doc) -> str | None:
    """A warning when none of the distinctive words of the typed seller name appear on the document's first page,
    e.g. 'Bidder 3 — AVTOSHYNY-PROZORO LLC' typed for a file that starts 'Bidder 4 — YEZAPCHASTYNY LLC'."""
    first = (doc.pages[0] if doc.pages else "")[:4000].casefold()
    words = [w for w in re.findall(r"[^\W\d_]{4,}", name.casefold()) if w not in _GENERIC_WORDS]
    if not words or any(w in first for w in words):
        return None
    return (f"The document does not mention '{name}'. It starts with '{doc.title[:90]}'. Check the right file was "
            f"uploaded, or rename the seller.")


def check_table(path: Path, needed: set[str], label: str) -> None:
    try:
        head, _ = read_csv(path)  # any encoding; comma, semicolon or tab separated
    except Exception as e:  # noqa: BLE001
        path.unlink(missing_ok=True)
        raise UploadError(f"{label}: could not read it as CSV ({e}).") from e
    missing = needed - {h.strip().lower() for h in head}
    if missing:
        path.unlink(missing_ok=True)
        raise UploadError(f"{label}: missing column(s) {', '.join(sorted(missing))}. "
                          f"See data/project_alpha for the expected layout.")


def _money(text: str) -> float | None:
    """An allowance as written: '20000', '20,000', '20.000 €', '20 000 грн', '$20,000.50'."""
    m = re.search(_NUM, text or "")
    if not m:
        return None
    try:
        return to_float(m.group(0), guess_decimal(text), money=True)
    except ValueError:
        return None


# column names a scope checklist CSV may use, in the main construction-market languages
_DESC_COLS = ("description", "item", "scope", "beschreibung", "leistung", "position", "désignation", "designation",
              "descripción", "descripcion", "descrizione", "opis", "omschrijving", "описание", "наименование",
              "опис", "найменування")
_ALLOW_COLS = ("allowance_usd", "allowance", "budget", "betrag", "montant", "importe", "importo", "kwota", "bedrag",
               "сумма", "бюджет", "сума")


def checklist_items(data: bytes, filename: str) -> list[dict]:
    """Scope checklist from what an estimator actually has: the JSON format, a CSV with a description column
    (allowance optional), or plain text with one item per line ("Freight to site | 20000")."""
    ext = Path(filename).suffix.lower()
    text = decode_text(data)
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
        first = text.splitlines()[0] if text.strip() else ""
        delim = max([",", ";", "\t"], key=first.count) if first else ","
        rows = list(csv.DictReader(io.StringIO(text), delimiter=delim))
        for r in rows:
            r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
            desc = next((r[c] for c in _DESC_COLS if r.get(c)), "")
            if desc:
                items.append({"scope_id": r.get("scope_id") or r.get("id") or None, "description": desc,
                              "allowance_usd": _money(next((r[c] for c in _ALLOW_COLS if r.get(c)), ""))})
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
        if not name:  # a blank name takes the spec's file name
            name = " ".join(re.sub(r"[_\-]+", " ", Path(spec[1] or "").stem).split())[:120] or "Untitled project"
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
                   bid: tuple[bytes, str] | None = None, bid_is_submittal: bool = False,
                   prequal: tuple[bytes, str] | None = None) -> dict:
        """Add a seller. A blank name takes the document's own title. bid_is_submittal: the submittal file also holds
        the price offer (common in public tenders), so it is used as the bid too. The result carries `warning` when
        the typed name does not appear in the document, so a mixed-up file is noticed at upload time."""
        if project.get("source") != "upload":
            raise UploadError("Create your own project first; the demo project's sellers are fixed.")
        name = " ".join(name.split())[:120]
        if len(project["vendors"]) >= 6:
            raise UploadError("Up to 6 sellers per project.")
        if name and any(v["name"].casefold() == name.casefold() for v in project["vendors"]):
            raise UploadError(f"A seller called '{name}' is already in this project. Use a different name, or remove "
                              "the other one first.")
        d = self.base / project["project_id"]
        incoming = save_file(*submittal, d / "_incoming", DOC_TYPES, f"{name or 'Seller'} submittal")
        try:
            check_document(incoming, f"{name or 'Seller'} submittal")
            doc = load_document(incoming)
        except Exception:
            incoming.unlink(missing_ok=True)
            raise
        doc_title = doc.title.strip()[:160]
        if not name:
            name = doc_title[:120] or "Seller"
            if any(v["name"].casefold() == name.casefold() for v in project["vendors"]):
                incoming.unlink(missing_ok=True)
                raise UploadError(f"A seller called '{name}' is already in this project. Type a different name.")
        base = slug(name, "seller")
        taken = {v["vendor_id"] for v in project["vendors"]}
        vid, n = base, 2
        while vid in taken:
            vid, n = f"{base}_{n}", n + 1
        sp = incoming.rename(d / f"{vid}_sub{incoming.suffix}")
        saved: list[Path] = [sp]
        try:
            v = {"vendor_id": vid, "name": name, "submittal": self._rel(sp), "doc_title": doc_title}
            if bid:
                bp = save_file(*bid, d / f"{vid}_bid", DOC_TYPES, f"{name} bid")
                saved.append(bp)
                check_document(bp, f"{name} bid")
                v["bid"] = self._rel(bp)
            elif bid_is_submittal:
                v["bid"] = v["submittal"]
            if prequal:
                qp = save_file(*prequal, d / f"{vid}_company", DOC_TYPES, f"{name} company papers")
                saved.append(qp)
                check_document(qp, f"{name} company papers")
                v["prequal"] = self._rel(qp)
        except Exception:
            for p in saved:
                p.unlink(missing_ok=True)
            raise
        warning = name_mismatch(name, doc)
        if warning:
            v["name_warning"] = warning
        project["vendors"].append(v)
        self.save(project)
        return v

    def list_projects(self) -> list[dict]:
        """Uploaded projects on this computer, newest first, so one can be reopened after a restart."""
        out = []
        for pj in self.base.glob("*/project.json") if self.base.exists() else []:
            try:
                p = json.loads(pj.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            out.append({"project_id": p.get("project_id", pj.parent.name), "name": p.get("name", pj.parent.name),
                        "package": p.get("package", ""), "sellers": len(p.get("vendors", [])),
                        "saved": pj.stat().st_mtime})
        return sorted(out, key=lambda x: x["saved"], reverse=True)

    def open_project(self, project_id: str) -> dict:
        if not re.fullmatch(r"[a-z0-9_]{1,60}", project_id or ""):
            raise UploadError("Unknown project.")
        pj = self.base / project_id / "project.json"
        if not pj.is_file():
            raise UploadError("Unknown project.")
        project = json.loads(pj.read_text(encoding="utf-8"))
        for v in project.get("vendors", []):  # projects uploaded before the name check get it now
            if "doc_title" not in v:
                try:
                    doc = load_document(REPO / v["submittal"])
                except Exception:  # noqa: BLE001 - a missing file shows up when it is opened
                    continue
                v["doc_title"] = doc.title.strip()[:160]
                w = name_mismatch(v["name"], doc)
                if w:
                    v["name_warning"] = w
        self.save(project)
        return project

    def rename_vendor(self, project: dict, vendor_id: str, name: str) -> dict:
        v = next((x for x in project["vendors"] if x["vendor_id"] == vendor_id), None)
        if v is None or project.get("source") != "upload":
            raise UploadError("Unknown seller.")
        name = " ".join(name.split())[:120]
        if not name:
            raise UploadError("Type a name.")
        if any(x is not v and x["name"].casefold() == name.casefold() for x in project["vendors"]):
            raise UploadError(f"A seller called '{name}' is already in this project.")
        v["name"] = name
        doc = load_document(REPO / v["submittal"])
        w = name_mismatch(name, doc)
        if w:
            v["name_warning"] = w
        else:
            v.pop("name_warning", None)
        self.save(project)
        return v

    def set_vendor_bid(self, project: dict, vendor_id: str, mode: str, bid: tuple[bytes, str] | None = None) -> dict:
        """Change a seller's price offer after upload: 'same' (the submittal holds the prices), 'file' (a separate
        bid document) or 'none'."""
        return self._set_vendor_doc(project, vendor_id, "bid", mode, bid, "bid", "price offer")

    def set_vendor_prequal(self, project: dict, vendor_id: str, mode: str,
                           papers: tuple[bytes, str] | None = None) -> dict:
        """A seller's company papers for pre-qualification (questionnaire, insurance certificate, bonding letter,
        safety record): 'file', 'same' (the submittal already holds them, as in many public tenders) or 'none'."""
        return self._set_vendor_doc(project, vendor_id, "prequal", mode, papers, "company", "company papers")

    def _set_vendor_doc(self, project: dict, vendor_id: str, key: str, mode: str, upload: tuple[bytes, str] | None,
                        stem: str, label: str) -> dict:
        v = next((x for x in project["vendors"] if x["vendor_id"] == vendor_id), None)
        if v is None or project.get("source") != "upload":
            raise UploadError("Unknown seller.")
        if mode not in {"same", "file", "none"}:
            raise UploadError(f"Unknown {label} option.")
        if mode == "file" and not upload:
            raise UploadError(f"Choose the {label} file, or paste a link.")
        old = v.get(key) if v.get(key) and v.get(key) != v["submittal"] else None
        if mode == "file":
            d = self.base / project["project_id"]
            bp = save_file(*upload, d / f"{vendor_id}_{stem}_new", DOC_TYPES, f"{v['name']} {label}")
            try:
                check_document(bp, f"{v['name']} {label}")
            except Exception:
                bp.unlink(missing_ok=True)
                raise
            if old:
                (REPO / old).unlink(missing_ok=True)
            final = bp.rename(d / f"{vendor_id}_{stem}{bp.suffix}")
            v[key] = self._rel(final)
        else:
            if old:
                (REPO / old).unlink(missing_ok=True)
            if mode == "same":
                v[key] = v["submittal"]
            else:
                v.pop(key, None)
        self.save(project)
        return v

    def set_vendor_revision(self, project: dict, vendor_id: str, upload: tuple[bytes, str] | None) -> dict:
        """A seller's resubmittal (revision B), kept beside the current submittal until a person adopts it.
        upload None removes it."""
        v = next((x for x in project["vendors"] if x["vendor_id"] == vendor_id), None)
        if v is None or project.get("source") != "upload":
            raise UploadError("Unknown seller.")
        if v.get("revision"):
            (REPO / v["revision"]).unlink(missing_ok=True)
            v.pop("revision")
        if upload:
            d = self.base / project["project_id"]
            rp = save_file(*upload, d / f"{vendor_id}_revision_new", DOC_TYPES, f"{v['name']} revision")
            try:
                check_document(rp, f"{v['name']} revision")
            except Exception:
                rp.unlink(missing_ok=True)
                raise
            n = 2
            while (d / f"{vendor_id}_rev{n}{rp.suffix}").exists():
                n += 1
            v["revision"] = self._rel(rp.rename(d / f"{vendor_id}_rev{n}{rp.suffix}"))
        self.save(project)
        return v

    def remove_vendor(self, project: dict, vendor_id: str) -> None:
        v = next((x for x in project["vendors"] if x["vendor_id"] == vendor_id), None)
        if v is None or project.get("source") != "upload":
            raise UploadError("Unknown seller.")
        for key in ("submittal", "bid", "prequal", "revision", "previous_submittal"):
            if v.get(key) and (key == "submittal" or v[key] != v["submittal"]):
                (REPO / v[key]).unlink(missing_ok=True)  # absolute paths stay absolute under "/"
        project["vendors"].remove(v)
        self.save(project)

    def save(self, project: dict) -> None:
        p = self.base / project["project_id"] / "project.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(project, indent=2), encoding="utf-8")

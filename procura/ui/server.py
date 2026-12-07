"""Demo UI: a web page on top of the same specialists Amber calls over MCP.

    python -m procura.ui                                  # http://127.0.0.1:8765, local only
    python -m procura.ui --host 0.0.0.0 --port $PORT      # hosted (e.g. Render)

Two modes:
  * replay - shows a recorded real-model run from demo/snapshot (free, instant, no key)
  * live   - runs the specialists now (needs ANTHROPIC_API_KEY in this process)

An engineer can also upload a spec (plus optional scope checklist, schedule and procurement log) to start a new
project, and each seller their submittal and bid. Uploads are saved under uploads/<project_id>/.

Hosting safely:
  * Each browser gets its own session (a cookie), so one visitor's uploads and runs are never shown to another.
  * If PROCURA_ACCESS_CODE is set, uploads and live model runs need that code; the home page, the recorded demo and
    the document viewer stay public. Without it (the local default) everything is open.
  * Serves only the documents listed in the visitor's current project.
"""

from __future__ import annotations

import argparse
import copy
import hmac
import json
import os
import secrets
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any, Awaitable, Callable

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .. import api, reviews, revisions
from ..ingest import load_document
from ..llm import backend
from ..offline import enforce_if_offline, is_offline
from ..web import LIBRARY_DIR
from ..specialists import compliance as comp
from ..tables import read_csv
from .links import fetch_link
from .uploads import MAX_BYTES, UploadError, UploadStore

ROOT = Path(__file__).resolve().parents[2]
STATIC = Path(__file__).resolve().parent / "static"
COOKIE = "procura_sid"
MAX_SESSIONS = 200
MAX_FAILED_CODES = 20          # wrong access codes allowed per window, across all visitors
FAILED_WINDOW_S = 600


class Session:
    """One visitor's results. One project at a time: the demo, or one uploaded in this session."""

    def __init__(self, demo: dict, unlocked: bool, demos: dict[str, dict] | None = None):
        self.demo = demo
        self.demos = demos or {demo.get("demo_id", "demo"): demo}  # every recorded demo project, by id
        self.unlocked = unlocked
        self.lock = threading.Lock()
        self.load(copy.deepcopy(demo))

    def load(self, project: dict) -> None:
        self.project = project
        self.mode = "empty"
        self.compliance: dict[str, dict] = {}
        self.leveling: dict | None = None
        self.risk: dict | None = None
        self.prequal: dict[str, dict] = {}  # vendor_id -> pre-qualification Envelope
        self.requirements: dict | None = None  # shared requirement-extraction run, when recorded
        self.products: dict | None = None  # product discovery Envelope
        self.suppliers: dict | None = None  # vendor discovery Envelope
        self.leveling_stale = False  # compliance changed after bid leveling ran
        self.reviews: dict[str, list[dict]] = {}  # "compliance:<vendor_id>" -> named reviewer decisions, in order
        self.revisions: dict[str, dict] = {}  # vendor_id -> {"compare": ..., "new_env": compliance of revision B}
        self.docs = self._doc_index()

    # ---- buyer-added requirements ----
    @property
    def buyer_reqs(self) -> list[dict]:
        return self.project.setdefault("buyer_requirements", [])

    def pending_buyer(self) -> dict[str, list[str]]:
        """Per seller with results: buyer requirements not checked yet."""
        want = [r["req_id"] for r in self.buyer_reqs]
        out = {}
        for vid, env in self.compliance.items():
            have = {f["requirement"]["req_id"] for f in env.get("result", {}).get("findings", [])}
            missing = [r for r in want if r not in have]
            if missing:
                out[vid] = missing
        return out

    def path(self, rel: str) -> str:
        return str(ROOT / rel)

    def _doc_index(self) -> dict[str, str]:
        p = self.project
        rels = [p["spec"]] + [v[k] for v in p["vendors"] for k in ("submittal", "bid", "prequal", "revision",
                                                                    "previous_submittal") if v.get(k)]
        if any(v.get("prequal") for v in p["vendors"]):
            rels.append(p.get("prequal_criteria") or "data/reference/prequal_criteria.json")
        rels += [p[k] for k in ("schedule", "procurement_log", "checklist") if p.get(k)]
        if p.get("schedule"):
            rels += ["data/reference/lead_time_history.csv", "data/reference/submittal_cycles.csv"]
        out = {Path(r).stem: r for r in rels}
        for env in (getattr(self, "products", None), getattr(self, "suppliers", None)):
            for d in ((env or {}).get("result") or {}).get("documents", []):
                out[d["doc_id"]] = d["path"]
        return out

    def doc_url(self, doc_id: str) -> str | None:
        for env in (self.products, self.suppliers):
            for d in ((env or {}).get("result") or {}).get("documents", []):
                if d["doc_id"] == doc_id and not d["url"].startswith("library:"):
                    return d["url"]
        return self.project.get("links", {}).get(doc_id)

    def review_target(self, kind: str, vid: str) -> dict | None:
        env = (self.compliance if kind == "compliance" else self.prequal if kind == "prequal" else {}).get(vid)
        ok = env and env.get("specialist") in reviews.KINDS and "findings" in env.get("result", {})
        return env if ok else None

    def review_state(self) -> dict[str, dict[str, dict]]:
        out: dict[str, dict[str, dict]] = {"compliance": {}, "prequal": {}}
        for kind in out:
            for vid in (self.compliance if kind == "compliance" else self.prequal):
                if env := self.review_target(kind, vid):
                    out[kind][vid] = reviews.reviewed(env, self.reviews.get(f"{kind}:{vid}", []))
        return out

    def state(self) -> dict[str, Any]:
        p = self.project
        bids = [v for v in p["vendors"] if v.get("bid")]
        return {
            "project": p, "mode": self.mode, "has_key": can_run_live(),
            "model": model_label(), "offline": is_offline(),
            "compliance": self.compliance, "leveling": self.leveling, "risk": self.risk, "prequal": self.prequal,
            "requirements": self.requirements, "products": self.products, "suppliers": self.suppliers,
            "documents": sorted(self.docs),
            "source": p.get("source", "demo"),
            "demo_id": p.get("demo_id"),
            "demos": [{"id": k, "name": d["name"], "short": d.get("short", d["name"]), "note": d.get("note", ""),
                       "package": d.get("package", "")} for k, d in self.demos.items()],
            "locked": not self.unlocked,
            "buyer_requirements": self.buyer_reqs, "pending_buyer": self.pending_buyer(),
            "leveling_stale": self.leveling_stale,
            "reviews": self.review_state(),
            "revisions": {vid: {**r["compare"], "checked": r.get("new_env") is not None}
                          for vid, r in self.revisions.items()},
            "can": {"replay": bool(p.get("snapshot")), "compliance": bool(p["vendors"]),
                    "leveling": bool(bids), "risk": bool(p.get("schedule")),
                    "prequal": any(v.get("prequal") for v in p["vendors"]), "discovery": True},
            "discovery": discovery_defaults(p),
        }

    def run_risk(self) -> dict:
        p = self.project
        self.risk = api.run_delivery_risk(
            self.path(p["schedule"]), self.path(p["procurement_log"]), p["as_of"],
            leveling=self.leveling, leveling_tag=p.get("leveling_tag"),
        )
        return self.risk


class Sessions:
    """Session per browser cookie, oldest dropped past MAX_SESSIONS. In memory: a restart starts everyone fresh."""

    def __init__(self, demo: dict, access_code: str, demos: dict[str, dict] | None = None):
        self.demo, self.access_code, self.demos = demo, access_code, demos
        self.items: OrderedDict[str, Session] = OrderedDict()
        self.lock = threading.Lock()
        self.failed: deque[float] = deque()

    def get(self, sid: str) -> tuple[str, Session]:
        with self.lock:
            if sid in self.items:
                self.items.move_to_end(sid)
                return sid, self.items[sid]
            sid = secrets.token_urlsafe(18)
            s = self.items[sid] = Session(self.demo, unlocked=not self.access_code, demos=self.demos)
            while len(self.items) > MAX_SESSIONS:
                self.items.popitem(last=False)
            return sid, s

    def try_code(self, code: str) -> bool | None:
        """True/False for right/wrong; None when too many wrong codes were tried recently."""
        now = time.monotonic()
        with self.lock:
            while self.failed and now - self.failed[0] > FAILED_WINDOW_S:
                self.failed.popleft()
            if len(self.failed) >= MAX_FAILED_CODES:
                return None
            ok = bool(self.access_code) and hmac.compare_digest(code.encode(), self.access_code.encode())
            if not ok:
                self.failed.append(now)
            return ok


async def _file(form, key: str) -> tuple[bytes, str] | None:
    f = form.get(key)
    if f is None or isinstance(f, str) or not getattr(f, "filename", ""):
        return None
    return await f.read(), f.filename


async def _file_or_link(form, key: str, label: str) -> tuple[tuple[bytes, str] | None, str | None]:
    """A field can be an uploaded file or, in its place, a link in `<key>_url`. Returns (file, link used)."""
    f = await _file(form, key)
    if f is not None:
        return f, None
    url = str(form.get(f"{key}_url", "") or "").strip()
    if not url:
        return None, None
    return await run_in_threadpool(fetch_link, url, label), url


Handler = Callable[[Request, Session], Awaitable[Response]]


def load_demos(project_path: Path) -> dict[str, dict]:
    """The given demo project first, then any other recorded demo next to it (demo/project_*.json)."""
    paths = [project_path] + sorted(p for p in project_path.parent.glob("project_*.json")
                                    if p.resolve() != project_path.resolve())
    out: dict[str, dict] = {}
    for path in paths:
        d = json.loads(path.read_text(encoding="utf-8"))
        key = path.stem.removeprefix("project_")
        d["demo_id"] = key
        out[key] = d
    return out


def discovery_defaults(p: dict) -> dict:
    """Starting values for the discovery forms: the project's own (demo), else from its package and sellers."""
    d = dict(p.get("discovery") or {})
    d.setdefault("item", p.get("package", ""))
    d.setdefault("unavailable", "")
    d.setdefault("exclude_makers", [])
    d.setdefault("trade", "")
    d.setdefault("region", "")
    d.setdefault("must_have", [])
    d.setdefault("exclude_vendors", [v["name"] for v in p.get("vendors", [])])
    return d


def can_run_live() -> bool:
    """Live runs need a cloud key, or the local open-weight backend (which needs none)."""
    b = backend()
    if b == "openai":  # an OpenAI-compatible server; a key is optional (a server on your own network may need none)
        return bool(os.getenv("PROCURA_OPENAI_MODEL", "").strip())
    return b == "local" or bool(os.getenv("ANTHROPIC_API_KEY"))


def model_label() -> str:
    if backend() == "local":
        return "local:" + os.getenv("PROCURA_LOCAL_MODEL", "qwen3:8b")
    if backend() == "openai":
        return os.getenv("PROCURA_OPENAI_MODEL", "") + " (OpenAI-compatible)"
    return os.getenv("PROCURA_MODEL", "claude-opus-5-5")


def build_app(project_path: Path, uploads_root: Path = ROOT, access_code: str | None = None) -> Starlette:
    demos = load_demos(project_path)
    demo = next(iter(demos.values()))
    code = (os.getenv("PROCURA_ACCESS_CODE", "") if access_code is None else access_code).strip()
    sessions = Sessions(demo, code, demos)
    store = UploadStore(uploads_root)

    def per_session(fn: Handler, guarded: bool = False):
        """Resolve the visitor's session from the cookie. guarded = costs money or writes files."""
        async def handler(request: Request) -> Response:
            sid, s = sessions.get(request.cookies.get(COOKIE, ""))
            if guarded and not s.unlocked:
                resp: Response = JSONResponse({"error": "Enter the access code to upload documents or run "
                                                        "live checks. The recorded demo is open to everyone.",
                                               "locked": True}, status_code=403)
            else:
                resp = await fn(request, s)
            resp.set_cookie(COOKIE, sid, max_age=7 * 24 * 3600, httponly=True, samesite="lax",
                            secure=request.url.scheme == "https")
            return resp
        return handler

    # no-cache: the pages name versioned assets (?v=N), so they must be re-checked after an update
    async def landing(_: Request):
        return FileResponse(STATIC / "landing.html", headers={"Cache-Control": "no-cache"})

    async def index(_: Request):
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    async def state(_: Request, s: Session):
        return JSONResponse(s.state())

    async def unlock(request: Request, s: Session):
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        ok = sessions.try_code(str(body.get("code", ""))[:200])
        if ok is None:
            return JSONResponse({"error": "Too many wrong codes. Try again in a few minutes."}, status_code=429)
        if not ok:
            return JSONResponse({"error": "That access code is not right."}, status_code=403)
        s.unlocked = True
        return JSONResponse(s.state())

    async def doc(request: Request, s: Session):
        doc_id = request.query_params.get("id", "")
        rel = s.docs.get(doc_id)
        if rel is None:
            return JSONResponse({"error": f"unknown document '{doc_id}'"}, status_code=404)
        if rel.endswith(".csv"):
            header, rows = read_csv(ROOT / rel)  # any encoding, comma or semicolon separated
            return JSONResponse({"doc_id": doc_id, "title": Path(rel).name, "kind": "table",
                                 "header": header, "rows": rows})
        if rel.endswith(".json"):
            text = json.dumps(json.loads((ROOT / rel).read_text(encoding="utf-8")), indent=2, ensure_ascii=False)
            return JSONResponse({"doc_id": doc_id, "title": Path(rel).name, "kind": "text", "pages": [text]})
        d = load_document(ROOT / rel)
        return JSONResponse({"doc_id": doc_id, "title": d.title, "kind": "text", "pages": d.pages,
                             "source_url": s.doc_url(doc_id)})

    async def replay(_: Request, s: Session):
        if not s.project.get("snapshot"):
            return JSONResponse({"error": "This project has no recorded run. Use Run live."},
                                status_code=400)
        snap = ROOT / s.project["snapshot"]["dir"]
        with s.lock:
            s.compliance = {v["vendor_id"]: json.loads((snap / f"compliance_{v['vendor_id']}.json")
                                                      .read_text(encoding="utf-8"))
                            for v in s.project["vendors"]}
            s.leveling = json.loads((snap / "leveling.json").read_text(encoding="utf-8"))
            req = snap / "requirements.json"
            s.requirements = json.loads(req.read_text(encoding="utf-8")) if req.exists() else None
            s.prequal = {v["vendor_id"]: json.loads(f.read_text(encoding="utf-8")) for v in s.project["vendors"]
                         if (f := snap / f"prequal_{v['vendor_id']}.json").exists()}
            s.products = json.loads(f.read_text(encoding="utf-8")) if (f := snap / "products.json").exists() else None
            s.suppliers = json.loads(f.read_text(encoding="utf-8")) if (f := snap / "suppliers.json").exists() else None
            s.docs = s._doc_index()
            s.reviews, s.revisions = {}, {}
            s.mode = "replay"
            s.risk = None
            if s.project.get("schedule"):  # delivery risk needs the project schedule
                await run_in_threadpool(s.run_risk)
        return JSONResponse(s.state())

    async def reset(_: Request, s: Session):
        with s.lock:
            s.compliance, s.leveling, s.risk, s.requirements, s.mode = {}, None, None, None, "live"
            s.prequal, s.products, s.suppliers = {}, None, None
            s.docs = s._doc_index()
            s.reviews, s.revisions = {}, {}
        return JSONResponse(s.state())

    def _need_key():
        if not can_run_live():
            msg = ("PROCURA_OPENAI_MODEL is not set for the UI server." if backend() == "openai" else
                   "ANTHROPIC_API_KEY is not set for the UI server. Start it with run_ui.ps1 to enter a key, or use "
                   "the recorded run.")
            return JSONResponse({"error": msg}, status_code=400)
        return None

    async def run_compliance(request: Request, s: Session):
        if (err := _need_key()) is not None:
            return err
        body = await request.json()
        v = next((x for x in s.project["vendors"] if x["vendor_id"] == body.get("vendor_id")), None)
        if v is None:
            return JSONResponse({"error": "unknown vendor"}, status_code=400)
        # Reuse the spec requirement list across vendors so every vendor is scored on the same list,
        # and add the buyer's own requirements as they stand now.
        used = next((c["result"]["requirements_used"] for c in s.compliance.values()
                     if "requirements_used" in c.get("result", {})), None)
        spec_reqs = [r for r in (used or []) if r.get("origin", "spec") == "spec"]
        buyer = list(s.buyer_reqs)
        reqs = spec_reqs + buyer if spec_reqs else None
        spec_path, subs = s.path(s.project["spec"]), [s.path(v["submittal"])]
        elig = bool(s.project.get("check_eligibility"))
        started = s.project
        out = await run_in_threadpool(api.run_compliance, spec_path, subs, v["vendor_id"], s.project["package"], reqs,
                                      None, elig)
        if reqs is None and buyer:  # first seller: the spec was just read; now check the buyer's additions too
            extra = await run_in_threadpool(api.run_compliance, spec_path, subs, v["vendor_id"],
                                            s.project["package"], buyer)
            out = comp.merge_findings(out, extra)
        if s.project is not started:
            return JSONResponse({"error": "The project changed while this step ran, so its result was not kept."}, status_code=409)
        out["result"]["requirements_used"] = [f["requirement"] for f in out["result"]["findings"]]
        s.compliance[v["vendor_id"]] = out
        s.mode = "live"
        return JSONResponse(s.state())

    # ---------- named reviewer decisions ----------
    async def review(request: Request, s: Session):
        body = await request.json()
        kind, vid = str(body.get("kind", "")), str(body.get("vendor_id", ""))
        env = s.review_target(kind, vid)
        if env is None:
            return JSONResponse({"error": "No results to review for this seller."}, status_code=400)
        try:
            d = reviews.make_decision(env, str(body.get("item", "")), str(body.get("reviewer", "")),
                                      str(body.get("action", "")), body.get("status") or None,
                                      str(body.get("reason", "")))
        except reviews.ReviewError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        with s.lock:
            s.reviews.setdefault(f"{kind}:{vid}", []).append(d)
        run_id = env.get("run_id")
        if run_id and reviews._RUN_ID.match(run_id) and (reviews.log_dir() / f"{run_id}.json").exists():
            with open(reviews.log_dir() / f"{run_id}.reviews.jsonl", "a", encoding="utf-8") as f:  # audit trail
                f.write(json.dumps(d, ensure_ascii=False) + "\n")
        return JSONResponse(s.state())

    async def export(request: Request, s: Session):
        kind, vid = request.query_params.get("kind", ""), request.query_params.get("vendor_id", "")
        env = s.review_target(kind, vid)
        if env is None:
            return JSONResponse({"error": "No results to export for this seller."}, status_code=400)
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = reviews.export_xlsx(env, s.reviews.get(f"{kind}:{vid}", []), Path(tmp) / "review.xlsx",
                                       env.get("run_id"))
            data = path.read_bytes()
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in vid)[:60] or "seller"
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="procura_{kind}_{safe}.xlsx"'})

    # ---------- resubmittals: revision B against the current submittal ----------
    def _vendor(s: Session, vid: str) -> dict | None:
        return next((x for x in s.project["vendors"] if x["vendor_id"] == vid), None)

    async def vendor_revision(request: Request, s: Session):
        if _too_big(request):
            return JSONResponse({"error": "Upload too large."}, status_code=413)
        form = await request.form()
        vid = str(form.get("vendor_id", ""))
        try:
            rev, url = (None, None) if form.get("mode") == "none" else \
                await _file_or_link(form, "revision", "Revised submittal")
            if rev is None and form.get("mode") != "none":
                return JSONResponse({"error": "Choose the revised submittal, or paste a link."}, status_code=400)
            with s.lock:
                v = store.set_vendor_revision(s.project, vid, rev)
                if url and v.get("revision"):
                    s.project.setdefault("links", {})[Path(v["revision"]).stem] = url
                    store.save(s.project)
                s.revisions.pop(vid, None)
                s.docs = s._doc_index()
        except UploadError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse(s.state())

    def _compare(s: Session, vid: str, new_env: dict | None) -> dict:
        v = _vendor(s, vid)
        old_docs, new_docs = [load_document(s.path(v["submittal"]))], [load_document(s.path(v["revision"]))]
        old_env = s.compliance.get(vid)
        if new_env is not None and old_env is not None:
            out = revisions.compare_runs(old_env, new_env, s.reviews.get(f"compliance:{vid}", []), old_docs,
                                         new_docs, old_env.get("run_id"))
        else:
            out = api.run_compare_revisions(old_submittals=[s.path(v["submittal"])],
                                            new_submittals=[s.path(v["revision"])])
        out["result"]["old_doc_id"], out["result"]["new_doc_id"] = old_docs[0].doc_id, new_docs[0].doc_id
        return out

    async def compare_revision(request: Request, s: Session):
        """Free: the document diff and possible substitutions, no model call."""
        vid = str((await request.json()).get("vendor_id", ""))
        v = _vendor(s, vid)
        if v is None or not v.get("revision"):
            return JSONResponse({"error": "Upload this seller's revised submittal first."}, status_code=400)
        out = await run_in_threadpool(_compare, s, vid, None)
        s.revisions[vid] = {"compare": out, "new_env": None}
        return JSONResponse(s.state())

    async def check_revision(request: Request, s: Session):
        """Paid: check revision B against the same requirement list, then compare requirement by requirement."""
        if (err := _need_key()) is not None:
            return err
        vid = str((await request.json()).get("vendor_id", ""))
        v, old_env = _vendor(s, vid), s.compliance.get(vid)
        if v is None or not v.get("revision"):
            return JSONResponse({"error": "Upload this seller's revised submittal first."}, status_code=400)
        if old_env is None or old_env.get("specialist") != "spec_compliance":
            return JSONResponse({"error": "Check the current submittal first, so there is something to compare "
                                          "against."}, status_code=400)
        reqs = old_env["result"].get("requirements_used") or [f["requirement"] for f in old_env["result"]["findings"]]
        started = s.project
        new_env = await run_in_threadpool(api.run_compliance, s.path(s.project["spec"]), [s.path(v["revision"])],
                                          vid, s.project["package"], reqs, None,
                                          bool(s.project.get("check_eligibility")))
        if s.project is not started:
            return JSONResponse({"error": "The project changed while this step ran, so its result was not kept."},
                                status_code=409)
        new_env["result"]["requirements_used"] = [f["requirement"] for f in new_env["result"]["findings"]]
        out = await run_in_threadpool(_compare, s, vid, new_env)
        s.revisions[vid] = {"compare": out, "new_env": new_env}
        return JSONResponse(s.state())

    async def adopt_revision(request: Request, s: Session):
        """Revision B becomes the seller's submittal: its check replaces the old one, and the sign-offs that still
        hold carry over. The old submittal stays in the project as previous_submittal."""
        vid = str((await request.json()).get("vendor_id", ""))
        v, r = _vendor(s, vid), s.revisions.get(vid)
        if v is None or not r or r.get("new_env") is None:
            return JSONResponse({"error": "Check revision B with the model first."}, status_code=400)
        with s.lock:
            old = v["submittal"]
            for k in ("bid", "prequal"):
                if v.get(k) == old:
                    v[k] = v["revision"]  # the submittal also held the prices or the company papers
            if v.get("previous_submittal") and s.project.get("source") == "upload":
                (ROOT / v["previous_submittal"]).unlink(missing_ok=True)
            v["previous_submittal"], v["submittal"] = old, v.pop("revision")
            s.compliance[vid] = r["new_env"]
            s.reviews[f"compliance:{vid}"] = [{k: x for k, x in d.items() if k != "note"}
                                              for d in r["compare"]["result"]["carried_decisions"]]
            s.revisions.pop(vid)
            if s.leveling:
                s.leveling_stale = True
            s.docs = s._doc_index()
            if s.project.get("source") == "upload":
                store.save(s.project)
        return JSONResponse(s.state())

    # ---------- buyer-added requirements ----------
    OPERATORS = {">=", "<=", "==", "present", "text"}

    def _save_project(s: Session):
        if s.project.get("source") == "upload":
            store.save(s.project)

    async def add_requirement(request: Request, s: Session):
        b = await request.json()
        attribute = str(b.get("attribute", "")).strip()[:80]
        text = " ".join(str(b.get("text", "")).split())[:400]
        op = str(b.get("operator", "text"))
        value = str(b.get("value", "") or "").strip()[:60] or None
        if len(text) < 5:
            return JSONResponse({"error": "Describe the requirement in a few words."}, status_code=400)
        if op not in OPERATORS:
            return JSONResponse({"error": "Unknown comparison."}, status_code=400)
        if op in {">=", "<=", "=="} and not value:
            return JSONResponse({"error": "Give the value to compare against, with its unit (e.g. 5 years)."},
                                status_code=400)
        with s.lock:
            if len(s.buyer_reqs) >= 20:
                return JSONResponse({"error": "Up to 20 buyer-added requirements per project."}, status_code=400)
            n = max([int(r["req_id"].split("-")[1]) for r in s.buyer_reqs] or [0]) + 1
            r = comp.buyer_requirement(n, attribute=attribute or text[:40], text=text, operator=op, value=value,
                                       critical=bool(b.get("critical")),
                                       added_at=time.strftime("%Y-%m-%d %H:%M"))
            s.buyer_reqs.append(r.model_dump(mode="json"))
            _save_project(s)
        return JSONResponse(s.state())

    async def remove_requirement(request: Request, s: Session):
        rid = str((await request.json()).get("req_id", ""))
        with s.lock:
            if not any(r["req_id"] == rid for r in s.buyer_reqs):
                return JSONResponse({"error": "Unknown requirement."}, status_code=400)
            s.project["buyer_requirements"] = [r for r in s.buyer_reqs if r["req_id"] != rid]
            for vid, env in list(s.compliance.items()):
                if any(f["requirement"]["req_id"] == rid for f in env["result"]["findings"]):
                    s.compliance[vid] = comp.drop_findings(env, {rid})
                    s.leveling_stale = s.leveling is not None
            _save_project(s)
        return JSONResponse(s.state())

    async def run_buyer_checks(request: Request, s: Session):
        """Check only the buyer requirements a seller has not been checked against yet."""
        if (err := _need_key()) is not None:
            return err
        vid = str((await request.json()).get("vendor_id", ""))
        v = next((x for x in s.project["vendors"] if x["vendor_id"] == vid), None)
        if v is None or vid not in s.compliance:
            return JSONResponse({"error": "Run the compliance check for this seller first."}, status_code=400)
        todo = set(s.pending_buyer().get(vid, []))
        if not todo:
            return JSONResponse(s.state())
        reqs = [r for r in s.buyer_reqs if r["req_id"] in todo]
        extra = await run_in_threadpool(api.run_compliance, s.path(s.project["spec"]), [s.path(v["submittal"])],
                                        vid, s.project["package"], reqs)
        if vid not in s.compliance:  # the project changed (or results were reset) meanwhile
            return JSONResponse({"error": "The project changed while this step ran, so its result was not kept."}, status_code=409)
        merged = comp.merge_findings(s.compliance[vid], extra)
        merged["result"]["requirements_used"] = [f["requirement"] for f in merged["result"]["findings"]]
        s.compliance[vid] = merged
        s.leveling_stale = s.leveling is not None
        s.mode = "live"
        return JSONResponse(s.state())

    async def run_leveling(_: Request, s: Session):
        if (err := _need_key()) is not None:
            return err
        p = s.project
        bids = [{"vendor_id": v["vendor_id"], "bid_path": s.path(v["bid"])} for v in p["vendors"] if v.get("bid")]
        if not bids:
            return JSONResponse({"error": "Bid leveling needs at least one seller's price offer: upload a bid, or tick "
                                          "'this file also contains the price offer' when adding the seller."},
                                status_code=400)
        if not p.get("checklist"):
            if p.get("source") != "upload":
                return JSONResponse({"error": "This project has no scope checklist."}, status_code=400)
            out_path = store.base / p["project_id"] / "scope_checklist.json"
            built = await run_in_threadpool(api.run_build_checklist, s.path(p["spec"]), str(out_path), p["package"])
            if not built["result"]["items"]:
                return JSONResponse({"error": "No priced items could be found in the spec to compare bids on. Upload "
                                              "a scope checklist instead."}, status_code=400)
            with s.lock:
                p["checklist"] = store._rel(out_path)
                p["checklist_auto"] = built["result"]["items"]
                store.save(p)
                if s.project is p:
                    s.docs = s._doc_index()
        out = await run_in_threadpool(api.run_level_bids, bids, s.path(p["checklist"]),
                                      s.compliance or None, p["package"])
        if s.project is not p:
            return JSONResponse({"error": "The project changed while this step ran, so its result was not kept."}, status_code=409)
        s.leveling = out
        s.leveling_stale = False
        s.mode = "live"
        return JSONResponse(s.state())

    async def run_prequal(request: Request, s: Session):
        """Pre-qualify one seller from its company papers; uses the bid leveling result when there is one."""
        if (err := _need_key()) is not None:
            return err
        vid = str((await request.json()).get("vendor_id", ""))
        p = s.project
        v = next((x for x in p["vendors"] if x["vendor_id"] == vid), None)
        if v is None or not v.get("prequal"):
            return JSONResponse({"error": "Add this seller's company papers first (Documents tab)."}, status_code=400)
        crit = p.get("prequal_criteria")
        out = await run_in_threadpool(api.run_prequalification, [s.path(v["prequal"])], vid, v["name"],
                                      s.path(crit) if crit else None, p.get("as_of"),
                                      p.get("prequal_required_through"), s.leveling)
        if s.project is not p:
            return JSONResponse({"error": "The project changed while this step ran, so its result was not kept."},
                                status_code=409)
        s.prequal[vid] = out
        s.mode = "live"
        return JSONResponse(s.state())

    def _where(body: dict) -> str | None:
        """None = the web; else the local library folder (always the library in offline mode)."""
        return str(LIBRARY_DIR) if is_offline() or body.get("where", "library") != "web" else None

    def _terms(x) -> list[str]:
        items = x if isinstance(x, list) else str(x or "").split(",")
        return [str(t).strip()[:120] for t in items if str(t).strip()][:10]

    async def run_products(request: Request, s: Session):
        """Find equivalent products for this project's spec (Part 2 product lines)."""
        if (err := _need_key()) is not None:
            return err
        body = await request.json()
        item = str(body.get("item", "")).strip()[:200]
        if not item:
            return JSONResponse({"error": "Say what is needed, e.g. '4000 A 480 V switchboard'."}, status_code=400)
        p = s.project
        reqs = (s.requirements or {}).get("result", {}).get("requirements")
        if not reqs:  # reuse the requirements a compliance run already extracted, instead of paying again
            env = next(iter(s.compliance.values()), None)
            reqs = [f["requirement"] for f in (env or {}).get("result", {}).get("findings", [])
                    if f["requirement"].get("origin") == "spec"] or None
        out = await run_in_threadpool(api.run_product_discovery, s.path(p["spec"]), item,
                                      str(body.get("unavailable", "")).strip()[:200], _terms(body.get("exclude")),
                                      reqs, max(1, min(int(body.get("max", 3) or 3), 5)), _where(body),
                                      p.get("package", ""))
        if s.project is not p:
            return JSONResponse({"error": "The project changed while this step ran, so its result was not kept."},
                                status_code=409)
        s.products = out
        s.docs = s._doc_index()
        s.mode = "live"
        return JSONResponse(s.state())

    async def run_suppliers(request: Request, s: Session):
        """Find new suppliers or subcontractors for a trade and region."""
        if (err := _need_key()) is not None:
            return err
        body = await request.json()
        trade = str(body.get("trade", "")).strip()[:200]
        if not trade:
            return JSONResponse({"error": "Say which trade or product, e.g. 'UL 891 switchboard manufacturers'."},
                                status_code=400)
        p = s.project
        out = await run_in_threadpool(api.run_vendor_discovery, trade, str(body.get("region", "")).strip()[:120],
                                      _terms(body.get("must_have")), _terms(body.get("exclude")), 6, 10,
                                      _where(body))
        if s.project is not p:
            return JSONResponse({"error": "The project changed while this step ran, so its result was not kept."},
                                status_code=409)
        s.suppliers = out
        s.docs = s._doc_index()
        s.mode = "live"
        return JSONResponse(s.state())

    async def run_risk(_: Request, s: Session):
        if not s.project.get("schedule"):
            return JSONResponse({"error": "Delivery risk needs a schedule and a procurement log."}, status_code=400)
        await run_in_threadpool(s.run_risk)
        return JSONResponse(s.state())

    # ---------- uploads: engineer creates the project, sellers add their documents ----------
    def _too_big(request: Request) -> bool:
        return int(request.headers.get("content-length") or 0) > 4 * MAX_BYTES + 1_000_000

    async def upload_project(request: Request, s: Session):
        if _too_big(request):
            return JSONResponse({"error": "Upload too large."}, status_code=413)
        form = await request.form()
        try:
            spec, spec_url = await _file_or_link(form, "spec", "Spec")
            if spec is None:
                return JSONResponse({"error": "The engineer's spec is required: upload a file or paste a link."},
                                    status_code=400)
            checklist, checklist_url = await _file_or_link(form, "checklist", "Scope checklist")
            schedule, schedule_url = await _file_or_link(form, "schedule", "Schedule")
            log, log_url = await _file_or_link(form, "procurement_log", "Procurement log")
            project = store.create_project(
                name=str(form.get("name", "")), package=str(form.get("package", "")), spec=spec,
                checklist=checklist, schedule=schedule, log=log,
                equipment_tag=str(form.get("equipment_tag", "")))
        except UploadError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        links = {Path(project[k]).stem: u for k, u in (("spec", spec_url), ("checklist", checklist_url),
                                                        ("schedule", schedule_url), ("procurement_log", log_url))
                 if u and project.get(k)}
        if links:
            project["links"] = links
            store.save(project)
        if str(form.get("check_eligibility", "")).lower() in {"on", "true", "1", "yes"}:
            project["check_eligibility"] = True
            store.save(project)
        with s.lock:
            s.load(project)
        return JSONResponse(s.state())

    async def upload_vendor(request: Request, s: Session):
        if _too_big(request):
            return JSONResponse({"error": "Upload too large."}, status_code=413)
        form = await request.form()
        name = str(form.get("name", "")).strip() or "Seller"
        try:
            sub, sub_url = await _file_or_link(form, "submittal", f"{name} submittal")
            if sub is None:
                return JSONResponse({"error": "The seller's submittal is required: upload a file or paste a link."},
                                    status_code=400)
            bid, bid_url = await _file_or_link(form, "bid", f"{name} bid")
            papers, papers_url = await _file_or_link(form, "prequal", f"{name} company papers")
            same = str(form.get("use_as_bid", "")).lower() in {"on", "true", "1", "yes"}
            with s.lock:
                v = store.add_vendor(s.project, name=str(form.get("name", "")), submittal=sub, bid=bid,
                                     bid_is_submittal=same and bid is None, prequal=papers)
                links = {Path(v[k]).stem: u for k, u in (("submittal", sub_url), ("bid", bid_url),
                                                         ("prequal", papers_url)) if u and v.get(k)}
                if papers is None and str(form.get("prequal_same", "")).lower() in {"on", "true", "1", "yes"}:
                    v = store.set_vendor_prequal(s.project, v["vendor_id"], "same")
                if links:
                    s.project.setdefault("links", {}).update(links)
                    store.save(s.project)
                s.docs = s._doc_index()
                s.leveling, s.risk = None, None  # a new seller changes the comparison
        except UploadError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse({**s.state(), "warning": v.get("name_warning")})

    async def rename_vendor(request: Request, s: Session):
        b = await request.json()
        try:
            with s.lock:
                v = store.rename_vendor(s.project, str(b.get("vendor_id", "")), str(b.get("name", "")))
                if s.leveling:
                    s.leveling_stale = True  # names appear in the leveling report
        except UploadError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse({**s.state(), "warning": v.get("name_warning")})

    async def vendor_bid(request: Request, s: Session):
        if _too_big(request):
            return JSONResponse({"error": "Upload too large."}, status_code=413)
        form = await request.form()
        try:
            bid, bid_url = await _file_or_link(form, "bid", "Price offer")
            with s.lock:
                vid = str(form.get("vendor_id", ""))
                v = store.set_vendor_bid(s.project, vid, str(form.get("mode", "")), bid)
                if bid_url and v.get("bid"):
                    s.project.setdefault("links", {})[Path(v["bid"]).stem] = bid_url
                    store.save(s.project)
                s.docs = s._doc_index()
                s.leveling = None  # the prices changed
        except UploadError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse(s.state())

    async def vendor_prequal(request: Request, s: Session):
        if _too_big(request):
            return JSONResponse({"error": "Upload too large."}, status_code=413)
        form = await request.form()
        try:
            papers, url = await _file_or_link(form, "prequal", "Company papers")
            with s.lock:
                vid = str(form.get("vendor_id", ""))
                v = store.set_vendor_prequal(s.project, vid, str(form.get("mode", "")), papers)
                if url and v.get("prequal"):
                    s.project.setdefault("links", {})[Path(v["prequal"]).stem] = url
                    store.save(s.project)
                s.docs = s._doc_index()
                s.prequal.pop(vid, None)  # the papers changed
        except UploadError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse(s.state())

    async def project_options(request: Request, s: Session):
        b = await request.json()
        with s.lock:
            if s.project.get("source") != "upload":
                return JSONResponse({"error": "Create your own project first."}, status_code=400)
            if "check_eligibility" in b:
                s.project["check_eligibility"] = bool(b["check_eligibility"])
            store.save(s.project)
        return JSONResponse(s.state())

    async def remove_vendor(request: Request, s: Session):
        body = await request.json()
        try:
            with s.lock:
                vid = str(body.get("vendor_id", ""))
                store.remove_vendor(s.project, vid)
                s.compliance.pop(vid, None)
                s.prequal.pop(vid, None)
                s.revisions.pop(vid, None)
                s.docs = s._doc_index()
                s.leveling, s.risk = None, None
        except UploadError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse(s.state())

    async def list_projects(_: Request, s: Session):
        return JSONResponse({"projects": store.list_projects() if s.unlocked else []})

    async def open_project(request: Request, s: Session):
        try:
            project = store.open_project(str((await request.json()).get("project_id", "")))
        except UploadError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        with s.lock:
            s.load(project)
        return JSONResponse(s.state())

    async def use_demo(request: Request, s: Session):
        try:
            want = str((await request.json()).get("demo", ""))
        except Exception:  # noqa: BLE001
            want = ""
        with s.lock:
            s.load(copy.deepcopy(s.demos.get(want, s.demo)))
        return JSONResponse(s.state())

    post = {"methods": ["POST"]}
    return Starlette(routes=[
        Route("/", landing),
        Route("/app", index),
        Route("/api/state", per_session(state)),
        Route("/api/doc", per_session(doc)),
        Route("/api/unlock", per_session(unlock), **post),
        Route("/api/replay", per_session(replay), **post),
        Route("/api/reset", per_session(reset), **post),
        Route("/api/run/compliance", per_session(run_compliance, guarded=True), **post),
        Route("/api/run/leveling", per_session(run_leveling, guarded=True), **post),
        Route("/api/run/risk", per_session(run_risk), **post),
        Route("/api/run/prequal", per_session(run_prequal, guarded=True), **post),
        Route("/api/run/products", per_session(run_products, guarded=True), **post),
        Route("/api/run/suppliers", per_session(run_suppliers, guarded=True), **post),
        Route("/api/upload/project", per_session(upload_project, guarded=True), **post),
        Route("/api/upload/vendor", per_session(upload_vendor, guarded=True), **post),
        Route("/api/upload/remove_vendor", per_session(remove_vendor, guarded=True), **post),
        Route("/api/upload/rename_vendor", per_session(rename_vendor, guarded=True), **post),
        Route("/api/upload/vendor_bid", per_session(vendor_bid, guarded=True), **post),
        Route("/api/upload/vendor_prequal", per_session(vendor_prequal, guarded=True), **post),
        Route("/api/upload/options", per_session(project_options, guarded=True), **post),
        Route("/api/project/demo", per_session(use_demo), **post),
        Route("/api/projects", per_session(list_projects)),
        Route("/api/project/open", per_session(open_project, guarded=True), **post),
        Route("/api/requirements/add", per_session(add_requirement), **post),
        Route("/api/requirements/remove", per_session(remove_requirement), **post),
        Route("/api/run/buyer_checks", per_session(run_buyer_checks, guarded=True), **post),
        Route("/api/review", per_session(review), **post),
        Route("/api/upload/vendor_revision", per_session(vendor_revision, guarded=True), **post),
        Route("/api/revision/compare", per_session(compare_revision), **post),
        Route("/api/revision/check", per_session(check_revision, guarded=True), **post),
        Route("/api/revision/adopt", per_session(adopt_revision), **post),
        Route("/api/export", per_session(export)),
        Mount("/static", StaticFiles(directory=STATIC), name="static"),
    ])


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    ap = argparse.ArgumentParser(prog="procura-ui")
    ap.add_argument("--project", default=str(ROOT / "demo" / "project_alpha.json"))
    ap.add_argument("--host", default=os.getenv("HOST", "127.0.0.1"),
                    help="127.0.0.1 = this computer only (default); 0.0.0.0 when hosted")
    ap.add_argument("--port", type=int, default=int(os.getenv("PORT", "8765")))
    a = ap.parse_args(argv)
    os.environ.setdefault("PROCURA_LOG_DIR", str(ROOT / "runs"))
    if a.host not in ("127.0.0.1", "localhost") and not os.getenv("PROCURA_ACCESS_CODE"):
        print("WARNING: listening publicly with no PROCURA_ACCESS_CODE: anyone can upload and run live checks on your key.")
    if enforce_if_offline():
        print("OFFLINE MODE: local model only, local library search, every non-local connection blocked.")
    print(f"Procura UI on http://{a.host}:{a.port}  (model {model_label()}"
          f", {'live runs on' if can_run_live() else 'no key: replay only'}"
          f", access code {'on' if os.getenv('PROCURA_ACCESS_CODE') else 'off'})")
    uvicorn.run(build_app(Path(a.project)), host=a.host, port=a.port, log_level="warning",
                proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()

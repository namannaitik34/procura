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
  * If PROCURA_ACCESS_CODE is set, uploads and live Claude runs need that code; the home page, the recorded demo and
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

from .. import api
from ..ingest import load_document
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

    def __init__(self, demo: dict, unlocked: bool):
        self.demo = demo
        self.unlocked = unlocked
        self.lock = threading.Lock()
        self.load(copy.deepcopy(demo))

    def load(self, project: dict) -> None:
        self.project = project
        self.mode = "empty"
        self.compliance: dict[str, dict] = {}
        self.leveling: dict | None = None
        self.risk: dict | None = None
        self.requirements: dict | None = None  # shared requirement-extraction run, when recorded
        self.docs = self._doc_index()

    def path(self, rel: str) -> str:
        return str(ROOT / rel)

    def _doc_index(self) -> dict[str, str]:
        p = self.project
        rels = [p["spec"]] + [v[k] for v in p["vendors"] for k in ("submittal", "bid") if v.get(k)]
        rels += [p[k] for k in ("schedule", "procurement_log", "checklist") if p.get(k)]
        if p.get("schedule"):
            rels += ["data/reference/lead_time_history.csv", "data/reference/submittal_cycles.csv"]
        return {Path(r).stem: r for r in rels}

    def state(self) -> dict[str, Any]:
        p = self.project
        bids = [v for v in p["vendors"] if v.get("bid")]
        return {
            "project": p, "mode": self.mode, "has_key": bool(os.getenv("ANTHROPIC_API_KEY")),
            "model": os.getenv("PROCURA_MODEL", "claude-opus-5-5"),
            "compliance": self.compliance, "leveling": self.leveling, "risk": self.risk,
            "requirements": self.requirements,
            "documents": sorted(self.docs),
            "source": p.get("source", "demo"),
            "locked": not self.unlocked,
            "can": {"replay": bool(p.get("snapshot")), "compliance": bool(p["vendors"]),
                    "leveling": bool(p.get("checklist") and bids), "risk": bool(p.get("schedule"))},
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

    def __init__(self, demo: dict, access_code: str):
        self.demo, self.access_code = demo, access_code
        self.items: OrderedDict[str, Session] = OrderedDict()
        self.lock = threading.Lock()
        self.failed: deque[float] = deque()

    def get(self, sid: str) -> tuple[str, Session]:
        with self.lock:
            if sid in self.items:
                self.items.move_to_end(sid)
                return sid, self.items[sid]
            sid = secrets.token_urlsafe(18)
            s = self.items[sid] = Session(self.demo, unlocked=not self.access_code)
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


def build_app(project_path: Path, uploads_root: Path = ROOT, access_code: str | None = None) -> Starlette:
    demo = json.loads(project_path.read_text(encoding="utf-8"))
    code = (os.getenv("PROCURA_ACCESS_CODE", "") if access_code is None else access_code).strip()
    sessions = Sessions(demo, code)
    store = UploadStore(uploads_root)

    def per_session(fn: Handler, guarded: bool = False):
        """Resolve the visitor's session from the cookie. guarded = costs money or writes files."""
        async def handler(request: Request) -> Response:
            sid, s = sessions.get(request.cookies.get(COOKIE, ""))
            if guarded and not s.unlocked:
                resp: Response = JSONResponse({"error": "Enter the access code to upload documents or run Claude "
                                                        "live. The recorded demo is open to everyone.",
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
        if rel.endswith((".csv", ".json")):
            text = (ROOT / rel).read_text(encoding="utf-8")
            return JSONResponse({"doc_id": doc_id, "title": Path(rel).name, "kind": "table",
                                 "pages": [text]})
        d = load_document(ROOT / rel)
        return JSONResponse({"doc_id": doc_id, "title": d.title, "kind": "text", "pages": d.pages,
                             "source_url": s.project.get("links", {}).get(doc_id)})

    async def replay(_: Request, s: Session):
        if not s.project.get("snapshot"):
            return JSONResponse({"error": "This project has no recorded run. Use Run live with Claude."},
                                status_code=400)
        snap = ROOT / s.project["snapshot"]["dir"]
        with s.lock:
            s.compliance = {v["vendor_id"]: json.loads((snap / f"compliance_{v['vendor_id']}.json")
                                                      .read_text(encoding="utf-8"))
                            for v in s.project["vendors"]}
            s.leveling = json.loads((snap / "leveling.json").read_text(encoding="utf-8"))
            req = snap / "requirements.json"
            s.requirements = json.loads(req.read_text(encoding="utf-8")) if req.exists() else None
            s.mode = "replay"
            await run_in_threadpool(s.run_risk)
        return JSONResponse(s.state())

    async def reset(_: Request, s: Session):
        with s.lock:
            s.compliance, s.leveling, s.risk, s.requirements, s.mode = {}, None, None, None, "live"
        return JSONResponse(s.state())

    def _need_key():
        if not os.getenv("ANTHROPIC_API_KEY"):
            return JSONResponse({"error": "ANTHROPIC_API_KEY is not set for the UI server. Start it with "
                                          "run_ui.ps1 to enter a key, or use the recorded run."}, status_code=400)
        return None

    async def run_compliance(request: Request, s: Session):
        if (err := _need_key()) is not None:
            return err
        body = await request.json()
        v = next((x for x in s.project["vendors"] if x["vendor_id"] == body.get("vendor_id")), None)
        if v is None:
            return JSONResponse({"error": "unknown vendor"}, status_code=400)
        # Reuse the requirement list across vendors so every vendor is scored on the same list.
        reqs = next((c["result"]["requirements_used"] for c in s.compliance.values()
                     if "requirements_used" in c.get("result", {})), None)
        out = await run_in_threadpool(api.run_compliance, s.path(s.project["spec"]), [s.path(v["submittal"])],
                                      v["vendor_id"], s.project["package"], reqs)
        out["result"]["requirements_used"] = [f["requirement"] for f in out["result"]["findings"]]
        s.compliance[v["vendor_id"]] = out
        s.mode = "live"
        return JSONResponse(s.state())

    async def run_leveling(_: Request, s: Session):
        if (err := _need_key()) is not None:
            return err
        p = s.project
        bids = [{"vendor_id": v["vendor_id"], "bid_path": s.path(v["bid"])} for v in p["vendors"] if v.get("bid")]
        if not bids or not p.get("checklist"):
            return JSONResponse({"error": "Bid leveling needs the engineer's scope checklist and at least one "
                                          "seller's bid."}, status_code=400)
        s.leveling = await run_in_threadpool(api.run_level_bids, bids, s.path(p["checklist"]),
                                             s.compliance or None, p["package"])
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
            with s.lock:
                v = store.add_vendor(s.project, name=str(form.get("name", "")), submittal=sub, bid=bid)
                links = {Path(v[k]).stem: u for k, u in (("submittal", sub_url), ("bid", bid_url)) if u and v.get(k)}
                if links:
                    s.project.setdefault("links", {}).update(links)
                    store.save(s.project)
                s.docs = s._doc_index()
                s.leveling, s.risk = None, None  # a new seller changes the comparison
        except UploadError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse(s.state())

    async def remove_vendor(request: Request, s: Session):
        body = await request.json()
        try:
            with s.lock:
                vid = str(body.get("vendor_id", ""))
                store.remove_vendor(s.project, vid)
                s.compliance.pop(vid, None)
                s.docs = s._doc_index()
                s.leveling, s.risk = None, None
        except UploadError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse(s.state())

    async def use_demo(_: Request, s: Session):
        with s.lock:
            s.load(copy.deepcopy(s.demo))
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
        Route("/api/upload/project", per_session(upload_project, guarded=True), **post),
        Route("/api/upload/vendor", per_session(upload_vendor, guarded=True), **post),
        Route("/api/upload/remove_vendor", per_session(remove_vendor, guarded=True), **post),
        Route("/api/project/demo", per_session(use_demo), **post),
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
        print("WARNING: listening publicly with no PROCURA_ACCESS_CODE: anyone can upload and run Claude on your key.")
    print(f"Procura UI on http://{a.host}:{a.port}  (key {'set' if os.getenv('ANTHROPIC_API_KEY') else 'not set: replay only'}"
          f", access code {'on' if os.getenv('PROCURA_ACCESS_CODE') else 'off'})")
    uvicorn.run(build_app(Path(a.project)), host=a.host, port=a.port, log_level="warning",
                proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()

"""Demo UI: a local web page on top of the same specialists Amber calls over MCP.

    python -m procura.ui                 # http://127.0.0.1:8765
    python -m procura.ui --port 9000 --project demo/project_alpha.json

Two modes:
  * replay - shows a recorded real-model run from demo/snapshot (free, instant, no key)
  * live   - runs the specialists now (needs ANTHROPIC_API_KEY in this process)

An engineer can also upload a spec (plus optional scope checklist, schedule and procurement log) to start a new
project, and each seller their submittal and bid. Uploads are saved under uploads/<project_id>/.

Binds to 127.0.0.1 only. Serves only the documents listed in the current project.
"""

from __future__ import annotations

import argparse
import json
import os
import threading
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .. import api
from ..ingest import load_document
from .uploads import MAX_BYTES, UploadError, UploadStore

ROOT = Path(__file__).resolve().parents[2]
STATIC = Path(__file__).resolve().parent / "static"


class Session:
    """In-memory results for the page. One user, one project at a time: the demo, or one uploaded here."""

    def __init__(self, project_path: Path):
        self.demo = json.loads(project_path.read_text(encoding="utf-8"))
        self.lock = threading.Lock()
        self.load(self.demo)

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


async def _file(form, key: str) -> tuple[bytes, str] | None:
    f = form.get(key)
    if f is None or isinstance(f, str) or not getattr(f, "filename", ""):
        return None
    return await f.read(), f.filename


def build_app(project_path: Path, uploads_root: Path = ROOT) -> Starlette:
    s = Session(project_path)
    store = UploadStore(uploads_root)

    # no-cache: the pages name versioned assets (?v=N), so they must be re-checked after an update
    async def landing(_: Request):
        return FileResponse(STATIC / "landing.html", headers={"Cache-Control": "no-cache"})

    async def index(_: Request):
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    async def state(_: Request):
        return JSONResponse(s.state())

    async def doc(request: Request):
        doc_id = request.query_params.get("id", "")
        rel = s.docs.get(doc_id)
        if rel is None:
            return JSONResponse({"error": f"unknown document '{doc_id}'"}, status_code=404)
        if rel.endswith((".csv", ".json")):
            text = (ROOT / rel).read_text(encoding="utf-8")
            return JSONResponse({"doc_id": doc_id, "title": Path(rel).name, "kind": "table",
                                 "pages": [text]})
        d = load_document(ROOT / rel)
        return JSONResponse({"doc_id": doc_id, "title": d.title, "kind": "text", "pages": d.pages})

    async def replay(_: Request):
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

    async def reset(_: Request):
        with s.lock:
            s.compliance, s.leveling, s.risk, s.requirements, s.mode = {}, None, None, None, "live"
        return JSONResponse(s.state())

    def _need_key():
        if not os.getenv("ANTHROPIC_API_KEY"):
            return JSONResponse({"error": "ANTHROPIC_API_KEY is not set for the UI server. Start it with "
                                          "run_ui.ps1 to enter a key, or use the recorded run."}, status_code=400)
        return None

    async def run_compliance(request: Request):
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

    async def run_leveling(_: Request):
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

    async def run_risk(_: Request):
        if not s.project.get("schedule"):
            return JSONResponse({"error": "Delivery risk needs a schedule and a procurement log."}, status_code=400)
        await run_in_threadpool(s.run_risk)
        return JSONResponse(s.state())

    # ---------- uploads: engineer creates the project, sellers add their documents ----------
    def _too_big(request: Request) -> bool:
        return int(request.headers.get("content-length") or 0) > 4 * MAX_BYTES + 1_000_000

    async def upload_project(request: Request):
        if _too_big(request):
            return JSONResponse({"error": "Upload too large."}, status_code=413)
        form = await request.form()
        spec = await _file(form, "spec")
        if spec is None:
            return JSONResponse({"error": "The engineer's spec is required."}, status_code=400)
        try:
            project = store.create_project(
                name=str(form.get("name", "")), package=str(form.get("package", "")), spec=spec,
                checklist=await _file(form, "checklist"), schedule=await _file(form, "schedule"),
                log=await _file(form, "procurement_log"), equipment_tag=str(form.get("equipment_tag", "")))
        except UploadError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        with s.lock:
            s.load(project)
        return JSONResponse(s.state())

    async def upload_vendor(request: Request):
        if _too_big(request):
            return JSONResponse({"error": "Upload too large."}, status_code=413)
        form = await request.form()
        sub = await _file(form, "submittal")
        if sub is None:
            return JSONResponse({"error": "The seller's submittal is required."}, status_code=400)
        try:
            with s.lock:
                store.add_vendor(s.project, name=str(form.get("name", "")), submittal=sub,
                                 bid=await _file(form, "bid"))
                s.docs = s._doc_index()
                s.leveling, s.risk = None, None  # a new seller changes the comparison
        except UploadError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse(s.state())

    async def remove_vendor(request: Request):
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

    async def use_demo(_: Request):
        with s.lock:
            s.load(s.demo)
        return JSONResponse(s.state())

    return Starlette(routes=[
        Route("/", landing),
        Route("/app", index),
        Route("/api/state", state),
        Route("/api/doc", doc),
        Route("/api/replay", replay, methods=["POST"]),
        Route("/api/reset", reset, methods=["POST"]),
        Route("/api/run/compliance", run_compliance, methods=["POST"]),
        Route("/api/run/leveling", run_leveling, methods=["POST"]),
        Route("/api/run/risk", run_risk, methods=["POST"]),
        Route("/api/upload/project", upload_project, methods=["POST"]),
        Route("/api/upload/vendor", upload_vendor, methods=["POST"]),
        Route("/api/upload/remove_vendor", remove_vendor, methods=["POST"]),
        Route("/api/project/demo", use_demo, methods=["POST"]),
        Mount("/static", StaticFiles(directory=STATIC), name="static"),
    ])


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    ap = argparse.ArgumentParser(prog="procura-ui")
    ap.add_argument("--project", default=str(ROOT / "demo" / "project_alpha.json"))
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args(argv)
    os.environ.setdefault("PROCURA_LOG_DIR", str(ROOT / "runs"))
    print(f"Procura demo UI on http://127.0.0.1:{a.port}  (key {'set' if os.getenv('ANTHROPIC_API_KEY') else 'not set: replay only'})")
    uvicorn.run(build_app(Path(a.project)), host="127.0.0.1", port=a.port, log_level="warning")


if __name__ == "__main__":
    main()

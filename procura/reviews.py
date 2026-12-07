"""Named reviewer decisions: a person signs off every finding the specialists hand off, and the sign-off is kept.

The specialists never approve what they cannot prove; they hand it to a person (needs_human). This module records
what that person decided, by name:

  * accept    - the model's status stands (not allowed for a needs_review finding: a person must pick a status)
  * override  - the person sets the final status; a reason is required

Decisions are appended to runs/<run_id>.reviews.jsonl next to the saved run and never rewritten: a later decision on
the same item supersedes an earlier one, and both stay in the log. The model's own result is never changed; the
review is a layer on top, so the export shows the model's status and the person's side by side.

The reviewer name is what the person types. It is a record of who signed, not a login: put the app behind your own
sign-in (or PROCURA_ACCESS_CODE) if names must be proven.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .runlog import log_dir
from .specialists.compliance import recommend_from
from .xlsx import write_xlsx

_RUN_ID = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{6}$")
ACTIONS = ("accept", "override")


class ReviewError(ValueError):
    pass


def _compliance_key(f: dict) -> str:
    return f["requirement"]["req_id"]


def _prequal_key(f: dict) -> str:
    return f["criterion"]["crit_id"]


KINDS: dict[str, dict[str, Any]] = {
    "spec_compliance": {"key": _compliance_key, "final": ("complies", "deviates", "missing")},
    "vendor_prequalification": {"key": _prequal_key, "final": ("meets", "fails", "missing", "expires_early")},
}


def _kind(envelope: dict) -> dict:
    k = KINDS.get(envelope.get("specialist", ""))
    if k is None or "findings" not in envelope.get("result", {}):
        raise ReviewError(f"Runs of '{envelope.get('specialist')}' have no findings to review; reviews cover "
                          + " and ".join(KINDS) + ".")
    return k


def _findings(envelope: dict) -> dict[str, dict]:
    key = _kind(envelope)["key"]
    return {key(f): f for f in envelope["result"]["findings"]}


def make_decision(envelope: dict, item: str, reviewer: str, action: str, status: str | None = None,
                  reason: str = "", at: str | None = None) -> dict:
    """Check one decision against the run and return it as a record. Raises ReviewError with a plain reason."""
    kind, found = _kind(envelope), _findings(envelope)
    reviewer = " ".join((reviewer or "").split())
    reason = (reason or "").strip()
    if not reviewer:
        raise ReviewError("A decision needs the reviewer's name.")
    if len(reviewer) > 80:
        raise ReviewError("Reviewer name is too long (80 characters at most).")
    if item not in found:
        raise ReviewError(f"No finding '{item}' in this run.")
    if action not in ACTIONS:
        raise ReviewError(f"Action must be one of {', '.join(ACTIONS)}.")
    model_status = found[item]["status"]
    if action == "accept":
        if model_status == "needs_review":
            raise ReviewError("The model could not settle this one, so there is nothing to accept: override it with "
                              f"a status ({', '.join(kind['final'])}) and a reason.")
        if status not in (None, "", model_status):
            raise ReviewError("To change the status, override it (with a reason).")
        status = model_status
    else:
        if status not in kind["final"]:
            raise ReviewError(f"An override needs a final status: one of {', '.join(kind['final'])}.")
        if not reason:
            raise ReviewError("An override needs a reason, so the next person can see why.")
    return {"item": item, "reviewer": reviewer, "action": action, "status": status, "model_status": model_status,
            "reason": reason[:2000], "at": at or datetime.now(timezone.utc).isoformat(timespec="seconds")}


def reviewed(envelope: dict, decisions: list[dict]) -> dict:
    """The run as reviewed: each finding's model status, the latest decision on it, and its final status."""
    found = _findings(envelope)
    latest: dict[str, dict] = {}
    for d in decisions:
        # a decision answers what the model said; if a re-run changed the model's status, it no longer applies
        if d.get("item") in found and d.get("model_status") == found[d["item"]]["status"]:
            latest[d["item"]] = d
    items, open_items = [], []
    for key, f in found.items():
        d = latest.get(key)
        handoff = bool(f.get("needs_human")) or f["status"] == "needs_review"
        if handoff and d is None:
            open_items.append(key)
        items.append({"item": key, "model_status": f["status"], "needs_human": handoff, "decision": d,
                      "final_status": d["status"] if d else f["status"]})
    out = {
        "items": items,
        "open": open_items,
        "decided": len(latest),
        "overridden": sum(d["action"] == "override" and d["status"] != d["model_status"] for d in latest.values()),
        "reviewers": sorted({d["reviewer"] for d in latest.values()}),
        "ready_to_sign": not open_items,
    }
    if envelope.get("specialist") == "spec_compliance":
        if open_items:
            out["final_recommendation"] = "pending_review"
        else:
            crit = {_compliance_key(f): bool(f["requirement"].get("critical")) for f in found.values()}
            out["final_recommendation"], out["critical_open"] = recommend_from(
                [(i["final_status"], crit[i["item"]], i["item"]) for i in items])
    return out


# ------------------------------------------------------------------------------------------------ saved runs
def _check_run_id(run_id: str) -> str:
    if not _RUN_ID.match(run_id or ""):
        raise ReviewError(f"'{run_id}' is not a run id (they look like 20261207T190812Z-a1b2c3).")
    return run_id


def load_run(run_id: str) -> dict:
    p = log_dir() / f"{_check_run_id(run_id)}.json"
    if not p.exists():
        raise ReviewError(f"No saved run {run_id} under {log_dir()}.")
    return json.loads(p.read_text(encoding="utf-8"))


def load_decisions(run_id: str) -> list[dict]:
    p = log_dir() / f"{_check_run_id(run_id)}.reviews.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def record_decision(run_id: str, item: str, reviewer: str, action: str, status: str | None = None,
                    reason: str = "") -> dict:
    env = load_run(run_id)
    d = make_decision(env, item, reviewer, action, status, reason)
    with open(log_dir() / f"{run_id}.reviews.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(d, ensure_ascii=False) + "\n")
    return reviewed(env, load_decisions(run_id))


# ------------------------------------------------------------------------------------------------ Excel export
def _quote(srcs: list[dict]) -> tuple[str, str]:
    ok = [s for s in srcs if s.get("verified")]
    pick = ok or srcs
    quote = " | ".join(s.get("quote") or "" for s in pick if s.get("quote"))
    where = "; ".join(f"{s.get('doc_id')} p{s.get('page')}" for s in pick if s.get("doc_id"))
    return quote, where + ("" if ok or not pick else " (not verified)")


def export_rows(envelope: dict, decisions: list[dict], run_id: str | None = None) -> dict[str, list[list[Any]]]:
    rv = reviewed(envelope, decisions)
    by_item = {i["item"]: i for i in rv["items"]}
    r, meta = envelope["result"], envelope.get("meta") or {}
    compliance = envelope["specialist"] == "spec_compliance"
    summary: list[list[Any]] = [["Field", "Value"], ["Run", run_id or ""], ["Specialist", envelope["specialist"]]]
    if compliance:
        summary += [["Package", r.get("package", "")], ["Seller", r.get("vendor", "")],
                    ["Model recommendation", r.get("recommendation", "")],
                    ["Final recommendation (after review)", rv.get("final_recommendation", "")]]
        if r.get("coverage"):
            summary.append(["Spec coverage", r["coverage"].get("statement", "")])
    else:
        summary += [["Seller", r.get("vendor", "")], ["Model decision", r.get("decision", "")]]
    summary += [["Findings", len(rv["items"])], ["Handed to a person", sum(i["needs_human"] for i in rv["items"])],
                ["Still open", len(rv["open"])], ["Decided", rv["decided"]], ["Changed by a person", rv["overridden"]],
                ["Reviewers", ", ".join(rv["reviewers"])], ["Ready to sign", "yes" if rv["ready_to_sign"] else "no"],
                ["Model", meta.get("model", "")], ["Model cost (USD)", meta.get("cost_usd", "")],
                ["Exported at", datetime.now(timezone.utc).isoformat(timespec="seconds")]]

    head = (["Req", "Section", "Requirement (spec's words)", "Critical", "Required"] if compliance
            else ["Criterion", "Category", "Criterion", "Critical", "Required"])
    head += ["Seller's value", "Model status", "Confidence", "Evidence level", "Evidence quote", "Where",
             "Model's explanation", "Handed to a person", "Reviewer", "Decision", "Final status", "Reviewer's reason",
             "Decided at"]
    rows = [head]
    for f in r["findings"]:
        if compliance:
            q = f["requirement"]
            key = q["req_id"]
            first = [key, q.get("section", ""), q.get("text", ""), "yes" if q.get("critical") else "",
                     " ".join(x for x in (q.get("operator", ""), q.get("value") or "") if x)]
            value = f.get("submitted_value") or ""
        else:
            q = f["criterion"]
            key = q["crit_id"]
            first = [key, q.get("category", ""), q.get("text", ""), "yes" if q.get("critical") else "",
                     " ".join(x for x in (q.get("operator", ""), f.get("required_value") or q.get("value") or "") if x)]
            value = f.get("stated_value") or ""
        quote, where = _quote(f.get("evidence") or [])
        it = by_item[key]
        d = it["decision"] or {}
        rows.append(first + [value, f["status"], f.get("confidence"), f.get("evidence_level", ""), quote, where,
                             f.get("explanation", ""), "yes" if it["needs_human"] else "", d.get("reviewer", ""),
                             d.get("action", "open" if it["needs_human"] else ""), it["final_status"],
                             d.get("reason", ""), d.get("at", "")])
    log = [["When", "Item", "Reviewer", "Decision", "Model status", "Final status", "Reason"]]
    log += [[d.get("at"), d.get("item"), d.get("reviewer"), d.get("action"), d.get("model_status"), d.get("status"),
             d.get("reason")] for d in decisions]
    return {"Summary": summary, "Findings": rows, "Decision log": log}


WIDTHS = {"Summary": [34, 90],
          "Findings": [14, 10, 60, 8, 18, 24, 13, 11, 12, 60, 22, 60, 10, 18, 11, 13, 40, 21],
          "Decision log": [21, 14, 20, 10, 13, 13, 60]}


def export_xlsx(envelope: dict, decisions: list[dict], path: str | Path, run_id: str | None = None) -> Path:
    return write_xlsx(path, export_rows(envelope, decisions, run_id), WIDTHS)

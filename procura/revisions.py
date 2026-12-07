"""Resubmittal tracking: what changed between two revisions of a seller's submittal, with no model call.

A seller answers "revise and resubmit" with revision B. A reviewer then has to find what moved: which deviations were
fixed, whether anything that complied before now does not, whether a product was quietly swapped for another make or
model, and which of last round's sign-offs still hold. This module answers all four from what is already there:

  * findings  - the compliance runs of revision A and revision B, matched requirement by requirement:
                resolved / regressed / changed / value changed / unchanged / new / dropped
  * documents - a line-by-line diff of the two submittals (page numbers kept): added, removed, changed
  * substitutions - changed lines where the manufacturer, model or catalogue number differs, or a line labelled
                as one (Manufacturer:, Model:, Cat. No.) has a new value. A substitution always goes to a person:
                most specs allow one only with the engineer's approval
  * evidence  - revision A's verified quotes that are no longer in revision B (a requirement that complied on a
                sentence the seller has since deleted)
  * sign-offs - reviewer decisions on revision A carry forward only for requirements where nothing changed (same
                status, same value, evidence still there); everything else is listed to review again

Deterministic: same inputs, same answer, nothing is guessed.
"""

from __future__ import annotations

import difflib
import re
from typing import Any

from .grounding import _line_key, _running_lines, normalize, verify_quote
from .ingest import Document
from .units import parse_quantity

SPECIALIST = "revision_compare"
GOOD, BAD = {"complies"}, {"deviates", "missing"}
_RANK = {"complies": 0, "needs_review": 1, "missing": 2, "deviates": 2}
MAX_LINES = 200  # document changes listed; the counts always cover everything

# Makers whose names show up in electrical and mechanical submittals. A changed maker on a line is a substitution.
MAKERS = [
    "ABB", "Eaton", "Cutler-Hammer", "Schneider Electric", "Square D", "Siemens", "General Electric", "GE",
    "Mitsubishi", "Toshiba", "Hitachi", "Hyundai", "LS Electric", "Legrand", "Hubbell", "Leviton", "Powell",
    "Russelectric", "ASCO", "Zenith", "Cummins", "Kohler", "Generac", "Caterpillar", "MTU", "Rolls-Royce", "Perkins",
    "Vertiv", "Liebert", "APC", "Socomec", "Riello", "Delta", "Hammond", "Federal Pacific", "Howard Industries",
    "Virginia Transformer", "ERMCO", "WEG", "Prolec", "Bussmann", "Mersen", "Littelfuse", "Littelfuse", "Trane",
    "Carrier", "Daikin", "York", "Johnson Controls", "Lennox", "Danfoss", "Yaskawa", "Allen-Bradley", "Rockwell",
    "Belden", "Southwire", "Encore Wire", "Thomas & Betts", "nVent", "Chint", "Lovato", "Sécheron",
]
_MAKER_RE = re.compile(r"(?<![\w-])(" + "|".join(re.escape(m) for m in sorted(set(MAKERS), key=len, reverse=True))
                       + r")(?![\w-])")
_LABEL = re.compile(r"^\W*(manufacturer|make|maker|brand|model(?: line| no\.?| number)?|catalog(?:ue)?(?: no\.?| number)?|"
                    r"cat\.? no\.?|part(?: no\.?| number)|series|product line|frame)\s*[:=]\s*(.+)$", re.IGNORECASE)
_STANDARD = re.compile(r"^(UL|NEMA|ANSI|IEEE|NFPA|IEC|EN|ISO|CSA|ASTM|NEC|IP\d|C\d|\d+Y/\d+$)", re.IGNORECASE)
_TOKEN = re.compile(r"(?<![\w-])[A-Za-z0-9]+(?:[-/.][A-Za-z0-9]+)*(?![\w-])")


# ------------------------------------------------------------------------------------------------ documents
def _lines(doc: Document) -> list[tuple[int, str, str]]:
    """(page, key for comparing, the line as written) for every line that carries text."""
    boiler = _running_lines(doc)
    out = []
    for page in range(1, doc.page_count + 1):
        for raw in doc.page_text(page).splitlines():
            key = normalize(raw)
            if key and _line_key(raw) not in boiler and not re.fullmatch(r"[\W_]+", key):
                out.append((page, key, raw.strip()))
    return out


def _model_tokens(line: str) -> set[str]:
    out = set()
    for t in _TOKEN.findall(line):
        if len(t) < 4 or not re.search(r"\d", t) or not re.search(r"[A-Za-z]", t) or _STANDARD.match(t):
            continue  # "UL 891", "480Y/277", "C12.20", "3PH" are not product codes
        if parse_quantity(re.sub(r"(?<=\d)(?=[A-Za-z])", " ", t)):
            continue  # "40kA"
        out.add(t.upper())
    return out


def _makers(line: str) -> set[str]:
    return {m.lower() for m in _MAKER_RE.findall(line)}


def substitution(old: str, new: str) -> str | None:
    """Why a changed line looks like a different product, or None."""
    lo, ln = _LABEL.match(old), _LABEL.match(new)
    if lo and ln and lo.group(1).lower() == ln.group(1).lower() and normalize(lo.group(2)) != normalize(ln.group(2)):
        return f"{lo.group(1)} changed: '{lo.group(2).strip()}' -> '{ln.group(2).strip()}'"
    mo, mn = _makers(old), _makers(new)
    if mo != mn and (mo or mn):
        gone, came = sorted(mo - mn), sorted(mn - mo)
        return "manufacturer changed: " + (", ".join(gone) or "none named") + " -> " + (", ".join(came) or "none named")
    to, tn = _model_tokens(old), _model_tokens(new)
    if to != tn:  # includes a catalogue number that appears or disappears on a changed line
        return (f"model / catalogue number changed: {', '.join(sorted(to - tn)) or 'none given'} -> "
                f"{', '.join(sorted(tn - to)) or 'none given'}")
    return None


def diff_documents(old_docs: list[Document], new_docs: list[Document]) -> dict[str, Any]:
    old = [(d.doc_id, *x) for d in old_docs for x in _lines(d)]
    new = [(d.doc_id, *x) for d in new_docs for x in _lines(d)]
    sm = difflib.SequenceMatcher(a=[x[2] for x in old], b=[x[2] for x in new], autojunk=False)
    added, removed, changed, subs = [], [], [], []

    def at(x):
        return {"doc_id": x[0], "page": x[1], "text": x[3]}

    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        a, b = old[i1:i2], new[j1:j2]
        used: set[int] = set()
        for x in a:  # pair each old line with the most similar new line in the block
            best, score = None, 0.0
            for k, y in enumerate(b):
                if k not in used:
                    r = difflib.SequenceMatcher(a=x[2], b=y[2], autojunk=False).ratio()
                    if r > score:
                        best, score = k, r
            if best is not None and score >= 0.5:
                used.add(best)
                y = b[best]
                entry = {"old": at(x), "new": at(y)}
                if why := substitution(x[3], y[3]):
                    entry["substitution"] = why
                    subs.append(entry)
                changed.append(entry)
            else:
                removed.append(at(x))
        added += [at(y) for k, y in enumerate(b) if k not in used]
    # a maker or model that left in one place and arrived in another (a whole line rewritten) is a substitution too
    gone = set().union(*[_makers(x["text"]) for x in removed]) if removed else set()
    came = set().union(*[_makers(y["text"]) for y in added]) if added else set()
    if gone - came and came - gone:
        subs.append({"old": next(x for x in removed if _makers(x["text"]) & (gone - came)),
                     "new": next(y for y in added if _makers(y["text"]) & (came - gone)),
                     "substitution": f"manufacturer changed: {', '.join(sorted(gone - came))} -> "
                                     f"{', '.join(sorted(came - gone))}"})
    return {
        "counts": {"added": len(added), "removed": len(removed), "changed": len(changed),
                   "substitutions": len(subs)},
        "added": added[:MAX_LINES], "removed": removed[:MAX_LINES], "changed": changed[:MAX_LINES],
        "substitutions": subs,
        "truncated": max(len(added), len(removed), len(changed)) > MAX_LINES,
    }


# ------------------------------------------------------------------------------------------------ findings
def _value_key(v: str | None) -> str:
    return normalize(v or "")


def _change(old: dict | None, new: dict | None) -> str:
    if old is None:
        return "new"
    if new is None:
        return "dropped"
    a, b = old["status"], new["status"]
    if a != b:
        if b in GOOD:
            return "resolved"
        if a in GOOD or _RANK.get(b, 1) > _RANK.get(a, 1):
            return "regressed"
        return "changed"
    if _value_key(old.get("submitted_value")) != _value_key(new.get("submitted_value")):
        return "value_changed"
    return "unchanged"


def compare_runs(old_env: dict, new_env: dict, old_decisions: list[dict] | None = None,
                 old_docs: list[Document] | None = None, new_docs: list[Document] | None = None,
                 old_run_id: str | None = None) -> dict[str, Any]:
    """Two compliance results for the same seller (revision A, revision B) -> what changed. With the submittal
    documents of both revisions, also the document diff, substitutions and evidence that is gone."""
    for e in (old_env, new_env):
        if e.get("specialist") != "spec_compliance":
            raise ValueError("Both runs must be compliance runs (spec_compliance).")
    of = {f["requirement"]["req_id"]: f for f in old_env["result"]["findings"]}
    nf = {f["requirement"]["req_id"]: f for f in new_env["result"]["findings"]}
    # requirements re-extracted for revision B may carry new ids: match the rest by the spec's own words
    # (several requirements can quote one sentence: they pair up in order, with the attribute as a tie-break)
    by_text: dict[str, list[str]] = {}
    for k, f in of.items():
        if k not in nf:
            by_text.setdefault(normalize(f["requirement"]["text"]), []).append(k)
    pairs: dict[str, tuple[dict | None, dict | None]] = {}
    for k, f in nf.items():
        ok = k if k in of else None
        if ok is None and (cands := by_text.get(normalize(f["requirement"]["text"]))):
            same = [c for c in cands if normalize(of[c]["requirement"].get("attribute", ""))
                    == normalize(f["requirement"].get("attribute", ""))]
            ok = (same or cands)[0]
            cands.remove(ok)
        pairs[k] = (of.get(ok) if ok else None, f)
    matched_old = {p[0]["requirement"]["req_id"] for p in pairs.values() if p[0]}
    for k, f in of.items():
        if k not in matched_old:
            pairs[k] = (f, None)

    new_text = {d.doc_id: d for d in (new_docs or [])}
    items = []
    for k, (o, n) in pairs.items():
        req = (n or o)["requirement"]
        row = {"req_id": k, "section": req.get("section"), "attribute": req.get("attribute"),
               "critical": bool(req.get("critical")), "change": _change(o, n),
               "old_status": o and o["status"], "new_status": n and n["status"],
               "old_value": o and o.get("submitted_value"), "new_value": n and n.get("submitted_value")}
        if o and new_docs is not None:  # revision A's verified evidence that revision B no longer contains
            gone = []
            for s in o.get("evidence") or []:
                if not s.get("verified") or s.get("doc_id") == old_env["result"].get("spec_doc_id"):
                    continue
                if not any(verify_quote(d, s["quote"]).found for d in new_text.values()):
                    gone.append({"doc_id": s["doc_id"], "page": s.get("page"), "quote": s["quote"]})
            if gone:
                row["evidence_removed"] = gone
        items.append(row)
    order = {"regressed": 0, "resolved": 1, "changed": 2, "value_changed": 3, "new": 4, "dropped": 5, "unchanged": 6}
    items.sort(key=lambda r: (order[r["change"]], not r["critical"], r["section"] or "", r["req_id"]))
    counts = {c: sum(r["change"] == c for r in items) for c in order}

    carried, again = [], []
    if old_decisions:
        from .reviews import reviewed

        old_rv = {i["item"]: i for i in reviewed(old_env, old_decisions)["items"]}
        for r in items:
            d = (old_rv.get(r["req_id"]) or {}).get("decision")
            if not d:
                continue
            if r["change"] == "unchanged" and not r.get("evidence_removed"):
                carried.append({**d, "carried_from": old_run_id, "note": "unchanged in this revision"})
            else:
                again.append({"item": r["req_id"], "reviewer": d["reviewer"], "was": d["status"],
                              "why": r["change"].replace("_", " ") + (", evidence removed"
                                                                      if r.get("evidence_removed") else "")})

    docs = diff_documents(old_docs, new_docs) if old_docs is not None and new_docs is not None else None
    reasons = [f"{r['req_id']}: complied in the last revision, now {r['new_status']}" for r in items
               if r["change"] == "regressed"]
    reasons += [f"{r['req_id']}: evidence from the last revision is gone" for r in items if r.get("evidence_removed")]
    reasons += [f"Possible substitution ({s['new']['doc_id']} p{s['new']['page']}): {s['substitution']}"
                for s in (docs or {}).get("substitutions", [])]
    reasons += [f"{a['item']}: {a['reviewer']}'s sign-off needs a new look ({a['why']})" for a in again]
    summary = (f"{counts['resolved']} resolved, {counts['regressed']} regressed, {counts['changed']} changed status, "
               f"{counts['value_changed']} changed value, {counts['unchanged']} unchanged"
               + (f", {counts['new']} new" if counts["new"] else "") + (f", {counts['dropped']} dropped"
                                                                        if counts["dropped"] else "")
               + (f"; documents: {docs['counts']['changed']} lines changed, {docs['counts']['added']} added, "
                  f"{docs['counts']['removed']} removed, {docs['counts']['substitutions']} possible substitution(s)"
                  if docs else ""))
    return {
        "specialist": SPECIALIST,
        "result": {
            "vendor": new_env["result"].get("vendor"),
            "package": new_env["result"].get("package"),
            "old_recommendation": old_env["result"].get("recommendation"),
            "new_recommendation": new_env["result"].get("recommendation"),
            "summary": summary,
            "counts": counts,
            "items": items,
            "documents": docs,
            "carried_decisions": carried,
            "review_again": again,
        },
        "sources": [],
        "confidence": 1.0,
        "needs_human": bool(reasons),
        "human_review_reasons": reasons,
        "meta": {"model": None, "llm_calls": 0, "cost_usd": 0.0},
    }

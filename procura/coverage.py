"""Spec coverage: proof that no paragraph of the spec was silently skipped.

The model extracts requirements; this module accounts for the spec without the model. It splits the spec into its
paragraphs (CSI numbering: PART 2, 2.2, A., 1., a.), sorts each one, and matches every extracted requirement's
verified quote back to the paragraph it came from:

  * heading      - PART 2 - PRODUCTS, 2.2 RATINGS, END OF SECTION
  * lead_in      - a line that introduces a list ("comply with the following:"); its items are counted instead
  * informative  - no obligation in it (Part 1 text without shall / must / provide / not less than ...)
  * execution    - Part 3: installation and field tests, which a product submittal cannot show (extraction skips
                   them on purpose; they are counted, not hidden)
  * normative    - every other paragraph: all of Part 2 (it describes the product), and any paragraph with an
                   obligation word or a number with units

Every normative paragraph must be covered by at least one requirement. The ones that are not are listed by number
for a person, so a report says "41 of 43 normative paragraphs covered; 2.3.C and 2.5.D listed for review" instead of
leaving a gap nobody can see. This is the check that would have caught the first real-document run, where 10 of 11
listed standards were dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .grounding import _line_key, _running_lines, normalize
from .ingest import Document
from .units import parse_quantity

_PART = re.compile(r"^\s*#*\s*PART\s+(\d+)\b\W*(.*)$", re.IGNORECASE)
_ARTICLE = re.compile(r"^\s*#*\s*(\d+\.\d+)\s+([A-Z].*)$")  # "2.2 RATINGS", not "2.5 mm"
_LETTER = re.compile(r"^\s*([A-Z])\.\s+(.*)$")
_NUMBER = re.compile(r"^\s*(\d{1,2})\.\s+(.*)$")
_PAREN = re.compile(r"^\s*(\d{1,2})\)\s+(.*)$")  # "1)" sits under "a." (2.03.B.8.d.1)
_SMALL = re.compile(r"^\s*([a-z])[.)]\s+(.*)$")
_OBLIGATION = re.compile(
    r"\b(shall|must|provide[sd]?|furnish|required?|not acceptable|not permitted|not less than|not more than|"
    r"not exceed|minimum|maximum|at least|comply|conform|submit(?:ted|tals?)?|warrant(?:y|ed))\b", re.IGNORECASE)
# articles whose every paragraph is something the submittal must contain or the seller must meet
_NORMATIVE_ARTICLE = re.compile(r"SUBMITTAL|WARRANT|QUALITY ASSURANCE|QUALIFICATION", re.IGNORECASE)
_NOTE = re.compile(r"^~{3,}")
_END = re.compile(r"^\s*END OF SECTION", re.IGNORECASE)
MIN_MATCH = 12


@dataclass
class Paragraph:
    pid: str
    label: str
    page: int
    part: int | None  # the role of its PART: 1 general, 2 products, 3 execution (see _part_role)
    text: str
    article_title: str = ""
    kind: str = ""
    covered_by: list[str] | None = None


def _part_role(number: int, title: str) -> int:
    """CSI puts Products in PART 2 and Execution in PART 3, but some owners number differently (Chicago Public Schools:
    PART 2 General, PART 3 Products, PART 4 Execution). The title decides; the number only when there is none."""
    t = title.upper()
    if "PRODUCT" in t:
        return 2
    if "EXECUTION" in t or "INSTALLATION" in t:
        return 3
    if "GENERAL" in t:
        return 1
    return number


def split_paragraphs(spec: Document) -> list[Paragraph]:
    boiler = _running_lines(spec)
    out: list[Paragraph] = []
    part: int | None = None
    article = letter = number = small = title = ""
    cur: Paragraph | None = None

    def close():
        nonlocal cur
        if cur and cur.text.strip():
            out.append(cur)
        cur = None

    in_note = False
    for page in range(1, spec.page_count + 1):
        for line in spec.page_text(page).splitlines():
            s = line.strip()
            if _NOTE.match(s):  # "~~~ PROJECT NOTE ~~~ ... ~~~ END OF PROJECT NOTE ~~~": guidance to the spec editor
                in_note = "END" not in s.upper()
                close()
                continue
            if in_note or (s and _line_key(line) in boiler):  # running header or footer
                continue
            if not s:
                close()
                continue
            label = None
            if m := _PART.match(s):
                part, article, letter, number, small, title = (_part_role(int(m.group(1)), m.group(2)),
                                                               "", "", "", "", "")
                label = f"PART {m.group(1)}"
            elif m := _ARTICLE.match(s):
                article, letter, number, small, title = m.group(1), "", "", "", m.group(2)
                label = article
            elif m := _LETTER.match(s):
                letter, number, small = m.group(1), "", ""
                label = f"{article}.{letter}" if article else letter
            elif (m := _NUMBER.match(s)) and letter:
                number, small = m.group(1), ""
                label = f"{article}.{letter}.{number}" if article else f"{letter}.{number}"
            elif (m := _SMALL.match(s)) and number:
                small = m.group(1)
                label = f"{article}.{letter}.{number}.{small}"
            elif (m := _PAREN.match(s)) and number:
                label = ".".join(x for x in (article, letter, number, small, m.group(1)) if x)
            if label is not None or _END.match(s):
                close()
                cur = Paragraph(pid=f"P{len(out) + 1}", label=label or "END", page=page, part=part, text=s,
                                article_title=title)
            elif cur is None:
                cur = Paragraph(pid=f"P{len(out) + 1}", label=_continuation(article, letter, number), page=page,
                                part=part, text=s, article_title=title)
            else:
                cur.text += " " + s
        # a paragraph carries over a page break only through its text; the next page's lines start a new one unless
        # they continue it (no label): keep `cur` open so the text joins up.
    close()
    for i, p in enumerate(out, 1):
        p.pid = f"P{i}"
        p.kind = _kind(p)
    return out


def _continuation(article: str, letter: str, number: str) -> str:
    return ".".join(x for x in (article, letter, number) if x) or "-"


def _kind(p: Paragraph) -> str:
    t = re.sub(r"^\s*#+\s*", "", p.text).strip()
    body = re.sub(r"^(PART\s+\d+|\d+\.\d+|[A-Z]\.|\d{1,2}[.)]|[a-z][.)])\s*", "", t).strip(" -–—")
    if p.label == "END" or p.label.startswith("PART") or not body:
        return "heading"
    letters = [c for c in body if c.isalpha()]
    titled = p.label == "-" or re.fullmatch(r"\d+\.\d+", p.label)  # article titles, not list items like "UL 891."
    if titled and letters and body.upper() == body and len(body) < 80:
        return "heading"  # "2.2 RATINGS", "SECTION 26 24 13 - SWITCHBOARDS"
    if body.rstrip().endswith(":"):
        return "lead_in"
    if p.part == 3:
        return "execution"  # installation and field testing: not checkable against a product submittal
    if (p.part == 2 or _NORMATIVE_ARTICLE.search(p.article_title) or _OBLIGATION.search(body)
            or parse_quantity(body)):
        return "normative"
    return "informative"


def _fragments(quote: str) -> list[str]:
    return [f for f in (normalize(x) for x in re.split(r"\.\.\.|…", quote or "")) if len(f) >= 2]


def spec_coverage(spec: Document, requirements: list) -> dict:
    """requirements: Requirement models or dicts with `req_id` and `text` (the verified quote)."""
    paras = split_paragraphs(spec)
    norm = [normalize(p.text) for p in paras]
    for p in paras:
        p.covered_by = []
    for r in requirements:
        get = (lambda k: r.get(k)) if isinstance(r, dict) else (lambda k: getattr(r, k, None))
        rid, section, frags = get("req_id"), get("section"), _fragments(get("text"))
        joined = " ".join(frags)
        hits: set[int] = {i for i, n in enumerate(norm) if len(n) >= MIN_MATCH and n in joined}
        for f in frags:
            found = [i for i, n in enumerate(norm) if f in n]
            if len(f) < MIN_MATCH and len(found) > 1:  # "480Y/277 V" is in several paragraphs: use the section
                found = [i for i in found if paras[i].label == section]
            hits.update(found)
        for i in sorted(hits):
            paras[i].covered_by.append(rid)
            # a choice list ("one of the following:") is one 'in' requirement quoting the lead-in: it covers the items
            if get("operator") == "in" and paras[i].kind == "lead_in":
                for q in paras[i + 1:]:
                    if not q.label.startswith(paras[i].label + "."):
                        break
                    q.covered_by.append(rid)
    counts = {k: sum(p.kind == k for p in paras) for k in ("heading", "lead_in", "informative", "execution", "normative")}
    normative = [p for p in paras if p.kind == "normative"]
    covered = [p for p in normative if p.covered_by]
    uncovered = [p for p in normative if not p.covered_by]
    unmatched = [(r["req_id"] if isinstance(r, dict) else r.req_id) for r in requirements
                 if not any((r["req_id"] if isinstance(r, dict) else r.req_id) in p.covered_by for p in paras)]
    labels = ", ".join(p.label for p in uncovered[:12]) + (" ..." if len(uncovered) > 12 else "")
    statement = (f"{len(covered)} of {len(normative)} normative paragraphs have at least one requirement"
                 + (f"; not covered, for review: {labels}" if uncovered else "; none skipped"))
    return {
        "paragraphs": len(paras),
        **counts,
        "covered": len(covered),
        "statement": statement,
        "uncovered": [{"pid": p.pid, "label": p.label, "page": p.page, "text": p.text[:300]} for p in uncovered],
        "requirements_not_placed": unmatched,
        "map": [{"pid": p.pid, "label": p.label, "page": p.page, "kind": p.kind, "covered_by": p.covered_by}
                for p in paras],
    }

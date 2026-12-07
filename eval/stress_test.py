"""Stress test: thousands of generated cases against the code that checks the model's work. Free: no model is called.

    python eval/stress_test.py                 # about 3,100 cases, seed 1
    python eval/stress_test.py --seed 7        # a different set of cases
    python eval/stress_test.py --scale 3       # three times as many (about 9,300)

What it checks, each case built fresh from the seed:

  units      a value written in many styles ("65 kA", "65,000 A", "65.000 A" in a German document, "65 000 A") is
             read as the right number of base units, and a requirement check (>=, <=, ==) across different units
             gives the right pass / fail.
  quotes     real passages from the project documents are verified on the right page, even with curly quotes, odd
             spacing, capitals, "..." gaps or a wrong page number; a passage with one digit changed, or a made-up
             sentence, is NOT verified unless that text really is in the document.
  money      amounts in many formats ("$1,074,000", "USD 1,074,000", "EUR 1.074.000", "Rs 12,50,000", "$1.2 million")
             are read to the cent.
  weeks      lead-time phrases in several languages ("38-42 weeks", "44-48 Wochen", "6 mois") become weeks.
  leadtime   the lead-time agent on every Project Alpha item over many dates: no crash, P10 <= P50 <= P90, a valid
             confidence, and the same answer when run twice.

Exit code 0 when every case passes. Failures are written to eval/results/stress_test.txt.
"""

from __future__ import annotations

import argparse
import random
import sys
import time
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from procura import api  # noqa: E402
from procura.grounding import normalize, verify_quote  # noqa: E402
from procura.ingest import load_document  # noqa: E402
from procura.units import compare, parse_money, parse_quantity, parse_week_range  # noqa: E402

OUT = ROOT / "eval" / "results" / "stress_test.txt"


class Suite:
    def __init__(self, name: str):
        self.name, self.passed, self.failures = name, 0, []

    def check(self, ok: bool, case: str) -> None:
        if ok:
            self.passed += 1
        else:
            self.failures.append(case)

    @property
    def total(self) -> int:
        return self.passed + len(self.failures)


# ------------------------------------------------------------------------------------------------ number writing
def write_number(v: float, decimals: int, style: str) -> tuple[str, str | None]:
    """Write v the way a document might. Returns (text, decimal mark to tell the parser, or None)."""
    en = f"{v:,.{decimals}f}"
    if style == "en":
        return en, None
    if style == "plain":
        return f"{v:.{decimals}f}", None
    if style == "eu":  # 1.250,5
        return en.replace(",", "_").replace(".", ",").replace("_", "."), ","
    if style == "space":  # 1 250,5
        return en.replace(",", " ").replace(".", ","), ","
    raise ValueError(style)


UNITS = {  # dimension -> [(unit text, multiplier to the base unit)]
    "current": [("A", 1), ("kA", 1e3), ("amps", 1)],
    "voltage": [("V", 1), ("kV", 1e3), ("volts", 1)],
    "apparent_power": [("kVA", 1e3), ("MVA", 1e6), ("VA", 1)],
    "power": [("kW", 1e3), ("MW", 1e6), ("W", 1)],
    "length": [("mm", 1), ("cm", 10), ("in", 25.4)],
    "mass": [("kg", 1), ("lb", 0.45359237), ("lbs", 0.45359237)],
    "frequency": [("Hz", 1)],
}


def close(a: float, b: float, rel: float = 1e-9) -> bool:
    return abs(a - b) <= max(abs(a), abs(b)) * rel + 1e-9


def run_units(rng: random.Random, n: int) -> Suite:
    s = Suite("units")
    for _ in range(n // 2):  # read one value
        dim = rng.choice(list(UNITS))
        unit, mult = rng.choice(UNITS[dim])
        decimals = rng.choice([0, 0, 1, 2])
        v = round(rng.uniform(1, 99999), decimals)
        text, dec = write_number(v, decimals, rng.choice(["en", "plain", "eu", "space"]))
        written = f"{text}{rng.choice([' ', ''])}{unit}"
        q = parse_quantity(f"Rated {written} at site", dec)
        ok = q is not None and q.dimension == dim and close(q.value, v * mult)
        s.check(ok, f"'{written}' (decimal {dec!r}) -> {q}; expected {v * mult:g} {dim}")
    for _ in range(n - n // 2):  # compare a submitted value with a requirement, in different units
        dim = rng.choice([d for d in UNITS if len(UNITS[d]) > 1])
        (u1, m1), (u2, m2) = rng.choice(UNITS[dim]), rng.choice(UNITS[dim])
        r = round(rng.uniform(1, 9999), 1)
        factor = rng.choice([0.5, 0.9, 0.98, 1.0, 1.02, 1.1, 2.0])
        sub = round(r * m1 * factor / m2, 3)
        op = rng.choice([">=", "<=", "=="])
        rt, rdec = write_number(r, 1, rng.choice(["en", "eu"]))
        st, sdec = write_number(sub, 3, rng.choice(["en", "eu"]))
        rv, sv = r * m1, sub * m2
        tol = abs(rv) * 0.005
        expect = sv >= rv - tol if op == ">=" else sv <= rv + tol if op == "<=" else abs(sv - rv) <= tol
        margin = abs(sv - rv) - tol  # skip cases that sit on the tolerance edge after rounding
        if abs(margin) < abs(rv) * 1e-4:
            continue
        c = compare(f"{rt} {u1}", op, f"{st} {u2}", decimal_required=rdec, decimal_submitted=sdec)
        s.check(c.ok is expect, f"required {op} '{rt} {u1}', submitted '{st} {u2}': got {c.ok} ({c.detail}); "
                                f"expected {expect}")
    return s


# ------------------------------------------------------------------------------------------------ quotes
def load_docs() -> list:
    paths = sorted((ROOT / "data").glob("project_*/**/*.md"))
    docs = [load_document(p, doc_id=p.stem) for p in paths]
    return [d for d in docs if any(len(t) > 200 for t in d.pages)]


def anywhere(doc, quote: str) -> list[int]:
    """Independent answer: the pages whose normalised text contains the normalised quote."""
    q = normalize(quote)
    return [pg for pg in range(1, doc.page_count + 1) if q in normalize(doc.page_text(pg))]


def pick_span(rng: random.Random, doc) -> tuple[int, list[str]] | None:
    pages = [i for i in range(1, doc.page_count + 1) if len(doc.page_text(i)) > 200]
    pg = rng.choice(pages)
    words = doc.page_text(pg).split()
    for _ in range(20):
        k = rng.randint(6, 14)
        if len(words) <= k:
            return None
        i = rng.randrange(0, len(words) - k)
        span = words[i:i + k]
        joined = " ".join(span)
        # skip spans the generator can't rebuild faithfully: a hyphen at a line break, or text that already
        # contains an ellipsis (it would be split into pieces)
        if any(w.endswith("-") for w in span) or "..." in joined or "…" in joined:
            continue
        if len(normalize(joined)) >= 12:
            return pg, span
    return None


def run_quotes(rng: random.Random, n: int, docs: list) -> Suite:
    s = Suite("quotes")
    made = 0
    while made < n:
        doc = rng.choice(docs)
        got = pick_span(rng, doc)
        if not got:
            continue
        pg, span = got
        quote = " ".join(span)
        kind = rng.choice(["exact", "noise", "elided", "wrong_page", "digit", "invented"])
        if kind == "exact":
            r = verify_quote(doc, quote, pg)
            s.check(r.found and r.page in anywhere(doc, quote),
                    f"[exact] {doc.doc_id} p{pg}: '{quote}' -> {r}")
        elif kind == "noise":
            noisy = quote.upper() if rng.random() < 0.5 else quote
            noisy = noisy.replace("'", "’").replace('"', "“").replace(" ", rng.choice(["  ", " \n ", " "]))
            r = verify_quote(doc, noisy, pg)
            s.check(r.found and r.page in anywhere(doc, quote), f"[noise] {doc.doc_id} p{pg}: '{noisy}' -> {r}")
        elif kind == "elided":
            if len(span) < 9:
                continue
            a, b = span[:3], span[-3:]
            q2 = " ".join(a) + " ... " + " ".join(b)
            if len(normalize(" ".join(a))) < 6:
                continue
            r = verify_quote(doc, q2, pg)
            s.check(r.found, f"[elided] {doc.doc_id} p{pg}: '{q2}' -> {r}")
        elif kind == "wrong_page":
            if doc.page_count < 2:
                continue
            wrong = rng.choice([p for p in range(1, doc.page_count + 1) if p != pg])
            r = verify_quote(doc, quote, wrong)
            pages = anywhere(doc, quote)
            s.check(r.found and r.page in pages and (wrong in pages or "page corrected" in r.reason),
                    f"[wrong_page] {doc.doc_id} real p{pg}, cited p{wrong}: '{quote}' -> {r}")
        elif kind == "digit":
            idx = [i for i, ch in enumerate(quote) if ch.isdigit()]
            if not idx:
                continue
            i = rng.choice(idx)
            fake = quote[:i] + str((int(quote[i]) + rng.randint(1, 9)) % 10) + quote[i + 1:]
            r = verify_quote(doc, fake, pg)
            truth = bool(anywhere(doc, fake))
            s.check(r.found is truth, f"[digit] {doc.doc_id} p{pg}: '{fake}' -> found={r.found}, really in "
                                      f"document={truth}")
        else:  # invented
            fake = (f"The {rng.choice(['switchboard', 'generator', 'enclosure', 'breaker'])} shall be rated "
                    f"{rng.randint(11, 999)} {rng.choice(['kA', 'kW', 'V', 'mm'])} "
                    f"{rng.choice(['per UL 891', 'at 40 deg C', 'minimum', 'fully rated'])} {rng.randint(100, 9999)}")
            r = verify_quote(doc, fake, pg)
            truth = bool(anywhere(doc, fake))
            s.check(r.found is truth, f"[invented] {doc.doc_id}: '{fake}' -> found={r.found}, really={truth}")
        made += 1
    return s


# ------------------------------------------------------------------------------------------------ money
def indian(n: int) -> str:
    s = str(n)
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return ",".join([head] + groups + [tail]) if head else ",".join(groups + [tail])


def run_money(rng: random.Random, n: int) -> Suite:
    s = Suite("money")
    for _ in range(n):
        whole = rng.randint(1000, 9_999_999)
        cents = rng.choice([0, 0, rng.randint(1, 99)])
        v = whole + cents / 100
        en = f"{whole:,}" + (f".{cents:02d}" if cents else "")
        eu = f"{whole:,}".replace(",", ".") + (f",{cents:02d}" if cents else "")
        style = rng.choice(["usd", "usd_code", "code_after", "plain", "eur", "inr", "million"])
        if style == "usd":
            text = f"${en}"
        elif style == "usd_code":
            text = f"USD {en}"
        elif style == "code_after":
            text = f"{en} USD"
        elif style == "plain":
            text = f"${whole}" + (f".{cents:02d}" if cents else "")
        elif style == "eur":
            text = f"€ {eu}"
        elif style == "inr":
            v = float(whole)
            text = f"Rs {indian(whole)}"
        else:
            m = round(rng.uniform(1, 99), rng.choice([1, 2]))
            v = m * 1e6
            text = f"${m} million"
        got = parse_money(f"Base bid: {text}, freight included.")
        s.check(got is not None and abs(got - v) < 0.005, f"'{text}' -> {got}; expected {v:.2f}")
    return s


# ------------------------------------------------------------------------------------------------ weeks
def run_weeks(rng: random.Random, n: int) -> Suite:
    s = Suite("weeks")
    month = 365.25 / 12 / 7
    for _ in range(n):
        a = rng.randint(2, 50)
        b = a + rng.randint(1, 12)
        style = rng.choice(["en", "en_to", "de", "ru", "es", "single", "months_fr"])
        if style == "en":
            text, exp = f"{a}-{b} weeks", (a, b)
        elif style == "en_to":
            text, exp = f"{a} to {b} weeks", (a, b)
        elif style == "de":
            text, exp = f"{a}–{b} Wochen", (a, b)
        elif style == "ru":
            text, exp = f"{a}-{b} недель", (a, b)
        elif style == "es":
            text, exp = f"{a} a {b} semanas", (a, b)
        elif style == "single":
            text, exp = f"{a} weeks", (a, a)
        else:
            m = rng.randint(1, 18)
            text, exp = f"{m} mois", (round(m * month, 2), round(m * month, 2))
        got = parse_week_range(f"Lead time: {text} from approved drawings")
        s.check(got is not None and close(got[0], exp[0], 1e-6) and close(got[1], exp[1], 1e-6),
                f"'{text}' -> {got}; expected {exp}")
    return s


# ------------------------------------------------------------------------------------------------ lead time agent
def run_leadtime(rng: random.Random, n: int) -> Suite:
    s = Suite("leadtime")
    log = ROOT / "data" / "project_alpha" / "procurement_log.csv"
    tags = [ln.split(",", 1)[0] for ln in log.read_text(encoding="utf-8").splitlines()[1:] if ln.strip()]
    start = date(2026, 1, 1)
    for _ in range(n):
        tag = rng.choice(tags)
        as_of = (start + timedelta(days=rng.randint(0, 729))).isoformat()
        try:
            e1 = api.run_lead_time(str(log), tag, as_of)
            e2 = api.run_lead_time(str(log), tag, as_of)
        except Exception as ex:  # noqa: BLE001 - a crash is a failed case, recorded with its input
            s.check(False, f"{tag} as of {as_of}: crashed: {type(ex).__name__}: {ex}")
            continue
        r = e1["result"]
        p = [r.get("arrival_p10"), r.get("arrival_p50"), r.get("arrival_p90")]
        ordered = None in p or p[0] <= p[1] <= p[2]
        conf_ok = 0.0 <= e1["confidence"] <= 1.0
        same = e1["result"] == e2["result"]
        s.check(ordered and conf_ok and same,
                f"{tag} as of {as_of}: P10/P50/P90 {p}, confidence {e1['confidence']}, repeatable {same}")
    return s


# ------------------------------------------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--scale", type=float, default=1.0, help="multiply the number of cases")
    args = ap.parse_args()
    k = lambda base: max(1, int(base * args.scale))  # noqa: E731

    t0 = time.perf_counter()
    docs = load_docs()
    suites = []
    for name, fn in [("units", lambda r: run_units(r, k(1000))),
                     ("quotes", lambda r: run_quotes(r, k(1000), docs)),
                     ("money", lambda r: run_money(r, k(500))),
                     ("weeks", lambda r: run_weeks(r, k(300))),
                     ("leadtime", lambda r: run_leadtime(r, k(300)))]:
        t = time.perf_counter()
        suite = fn(random.Random(f"{args.seed}:{name}"))
        suites.append(suite)
        print(f"  {suite.name:<9} {suite.passed:>6} / {suite.total:<6} passed   ({time.perf_counter() - t:.1f} s)",
              flush=True)

    total = sum(x.total for x in suites)
    passed = sum(x.passed for x in suites)
    lines = [f"Stress test  seed {args.seed}  scale {args.scale}  documents {len(docs)}",
             f"Passed {passed} of {total} cases in {time.perf_counter() - t0:.1f} s", ""]
    for x in suites:
        lines.append(f"{x.name:<9} {x.passed} / {x.total}")
    for x in suites:
        if x.failures:
            lines += ["", f"--- {x.name}: {len(x.failures)} failed (first 50) ---", *x.failures[:50]]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nPassed {passed} of {total} cases. Report: {OUT.relative_to(ROOT)}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())

"""Interface checks: do the packages bought from different sellers work together?

Every other specialist looks at one package at a time. This one looks at the connections between them: the
transformer from one seller feeds the switchboard from another, the generator feeds the transfer switch, the board
feeds the UPS and the chiller. Each package can meet its own spec and the pair can still be wrong: a switchboard rated
for 42 kA fed by a transformer that can deliver 45 kA, a 480 V UPS on a 208 V board.

Pipeline (model reads, code checks):
  1. READ    - for each package the model lists its electrical ratings (kVA, voltages, impedance, short-circuit
               rating, ampere ratings, X"d, ...), each with a verbatim quote and page.
  2. GROUND  - code checks every quote is on the cited page and that the value is in the quote. Anything else is
               not used.
  3. CHECK   - code runs the screens below on every [source, load] link, with the arithmetic and assumptions shown:
                 * fault duty: worst-case fault current at each package's terminals (transformer full-load current
                   divided by its lowest impedance within tolerance; generator rated current divided by X"d) against
                   the package's short-circuit or withstand rating
                 * voltage, phase and frequency match between source output and load input (and a UPS bypass input)
                 * capacity: the load's ampere rating against the source's full-load current
                 * transformer secondary protection (NEC 450.3(B) at 125 %, next standard size per 240.6(A))
                 * bus ampacity at least the main device rating
                 * ground-fault protection of equipment on a 1000 A or larger solidly grounded wye service (NEC 230.95)
  4. DECIDE  - code rolls the checks up: conflict / investigate / incomplete / coordinated.

These are screens, not a short-circuit or coordination study. Cable impedance is ignored, which only makes fault
current higher (conservative). Every check that does not pass goes to the engineer of record.
"""

from __future__ import annotations

import math
import re
import time

from pydantic import BaseModel, Field

from ..grounding import ground_source, normalize
from ..ingest import Document
from ..llm import LLM, LLMRefusal
from ..schemas import (
    Envelope,
    InterfaceCheck,
    InterfaceReport,
    InterfaceStatus,
    Rating,
    RunMeta,
    Source,
)
from ..units import Quantity, parse_quantity

SPECIALIST = "interface_check"

KINDS = ("transformer", "switchboard", "panelboard", "switchgear", "generator", "ats", "ups", "chiller", "other")
SOURCES = ("transformer", "generator")  # packages that create the fault current downstream of them

RATINGS: dict[str, str] = {
    "kva": "apparent power rating (kVA / MVA)",
    "kw": "real power rating (kW), e.g. a generator's standby or prime rating",
    "power_factor": "rated power factor, e.g. 0.8",
    "voltage": "rated system voltage of equipment that has one voltage, e.g. '480Y/277 V'",
    "primary_voltage": "transformer primary voltage",
    "secondary_voltage": "transformer secondary voltage, e.g. '480Y/277 V'",
    "input_voltage": "UPS rectifier input voltage",
    "bypass_voltage": "UPS bypass input voltage",
    "output_voltage": "UPS output voltage",
    "phases": "number of phases",
    "frequency": "frequency in Hz",
    "impedance": "transformer percent impedance (%Z)",
    "impedance_tolerance": "tolerance on %Z if stated, e.g. '+/- 7.5 %'",
    "subtransient_reactance": "generator subtransient reactance X\"d, as % or per unit",
    "sccr": "short-circuit current rating, withstand rating (WCR) or interrupting rating of the assembly, in kA",
    "bus_ampacity": "main bus ampere rating",
    "main_device": "main breaker or main switch ampere rating (frame or trip as stated)",
    "rated_current": "continuous ampere rating of a transfer switch, UPS input, or a chiller's MCA",
    "mocp": "maximum overcurrent protection (MOCP) of a chiller or other unit",
    "ground_fault_protection": "a statement that ground-fault protection of equipment is provided",
}
TEXT_RATINGS = {"ground_fault_protection"}
DIMENSION = {"kva": "apparent_power", "kw": "power", "voltage": "voltage", "primary_voltage": "voltage",
             "secondary_voltage": "voltage", "input_voltage": "voltage", "bypass_voltage": "voltage",
             "output_voltage": "voltage", "frequency": "frequency", "impedance": "percent",
             "impedance_tolerance": "percent", "sccr": "current", "bus_ampacity": "current", "main_device": "current",
             "rated_current": "current", "mocp": "current"}
# When two documents give different figures, the check uses the one that is worse for the check (and never passes).
CONSERVATIVE = {"sccr": min, "rated_current": min, "bus_ampacity": min, "impedance": min,
                "subtransient_reactance": min, "impedance_tolerance": max, "kva": max, "kw": max, "main_device": max}

# NEC 240.6(A) standard ampere ratings of fuses and inverse-time breakers.
STANDARD_SIZES = [15, 20, 25, 30, 35, 40, 45, 50, 60, 70, 80, 90, 100, 110, 125, 150, 175, 200, 225, 250, 300, 350,
                  400, 450, 500, 600, 700, 800, 1000, 1200, 1600, 2000, 2500, 3000, 4000, 5000, 6000]
DEFAULT_Z_TOLERANCE = 0.075  # IEEE C57.12.00: +/-7.5 % on %Z for two-winding transformers above 2.5 %Z
DEFAULT_GEN_PF = 0.8
VOLT_TOL = 0.005

READ_SYSTEM = f"""You read the submittal documents for one package of electrical or mechanical equipment and list its
ratings. Code will check every quote against the page and do all the arithmetic; you only find and copy.

Rating names you may use (use only these):
{chr(10).join(f"- {k}: {v}" for k, v in RATINGS.items())}

Rules:
- One entry per stated rating: name, value exactly as written with its unit, doc_id, page, and a verbatim quote from
  that page that contains the value. Copy the quote character for character; do not fix typos or units.
- Report only ratings of the equipment offered in this package, not of other equipment the document mentions.
- If a catalogue lists several options and does not mark which one is offered, report each option as its own entry.
  Code sends the choice to a person.
- Do not compute, convert or infer anything. If a rating is not stated, leave it out.
"""


class _Stated(BaseModel):
    name: str = Field(description="One of the rating names in the instructions")
    value: str = Field(description="Exactly as written, with units")
    doc_id: str
    page: int
    quote: str = Field(description="Verbatim from the page; contains the value")


class _Reading(BaseModel):
    ratings: list[_Stated]


# ---------------------------------------------------------------------------------------------------- READ / GROUND


def _first_number(text: str) -> str | None:
    m = re.search(r"\d+(?:[.,]\d+)*", text or "")
    return m.group(0).replace(",", "").rstrip(".") if m else None


def _value_in_quote(value: str, quote: str) -> bool:
    num = _first_number(value)
    if num is None:
        return False
    flat = re.sub(r"(?<=\d)[,\s](?=\d{3}\b)", "", normalize(quote))  # "65,000" / "65 000" -> "65000"
    return re.search(rf"(?<![\d.]){re.escape(num)}(?![\d])", flat) is not None


def read_package(tag: str, kind: str, docs: list[Document], llm: LLM) -> list[Rating]:
    user = (f"Package {tag} ({kind}).\n\n<documents>\n" + "\n".join(d.render(max_chars=300_000) for d in docs)
            + "\n</documents>")
    reading = llm.parse(system=READ_SYSTEM, user=user, schema=_Reading, task=f"interfaces_{tag}")
    by_id = {d.doc_id: d for d in docs}
    out = []
    for s in reading.ratings:
        if s.name not in RATINGS:
            continue
        src, res = ground_source(Source(doc_id=s.doc_id, page=s.page, quote=s.quote), by_id)
        note, used = None, True
        if not res.found:
            used, note = False, f"quote not verified ({res.reason}); not used"
        elif s.name not in TEXT_RATINGS and not _value_in_quote(s.value, s.quote):
            used, note = False, f"value '{s.value}' is not in the quote; not used"
        elif s.name in DIMENSION and _quantity(s.name, s.value) is None:
            used, note = False, f"'{s.value}' could not be read as a {DIMENSION[s.name]}; not used"
        out.append(Rating(package=tag, name=s.name, value=s.value, source=src, used=used, note=note))
    return out


# ---------------------------------------------------------------------------------------------------- values


def _quantity(name: str, value: str) -> Quantity | None:
    if name == "subtransient_reactance":
        return _pu(value)
    if name == "phases":
        return _phases(value)
    if name == "power_factor":
        n = _first_number(value)
        if n is None:
            return None
        v = float(n)
        v = v / 100 if v > 1 else v
        return Quantity(v, "ratio", value) if 0 < v <= 1 else None
    q = parse_quantity(value)
    if q is None or (name in DIMENSION and q.dimension != DIMENSION[name]):
        return None
    if name == "impedance_tolerance":
        return Quantity(abs(q.value), q.dimension, q.raw)
    return q


def _pu(value: str) -> Quantity | None:
    """X"d as per unit: '12 %', '0.12 pu', '0.12'."""
    q = parse_quantity(value)
    if q is not None and q.dimension == "percent":
        return Quantity(q.value / 100, "per_unit", value)
    n = _first_number(value)
    if n is None or q is not None:
        return None
    v = float(n)
    return Quantity(v, "per_unit", value) if 0 < v < 1 else None


def _phases(value: str) -> Quantity | None:
    t = value.lower()
    if re.search(r"\b3\b|three|3-?ph|3ø|3φ", t):
        return Quantity(3, "phases", value)
    if re.search(r"\b1\b|single|1-?ph|1ø|1φ", t):
        return Quantity(1, "phases", value)
    return None


class _Value:
    """One rating of one package, after the conservative pick among the documents' figures."""

    def __init__(self, ratings: list[Rating], name: str):
        self.name = name
        self.ratings = ratings
        qs = [(r, _quantity(name, r.value)) for r in ratings]
        qs = [(r, q) for r, q in qs if q is not None]
        self.distinct = sorted({round(q.value, 6) for _, q in qs})
        self.conflict = len(self.distinct) > 1
        if not qs:
            self.q, self.sources = None, []
            return
        pick = CONSERVATIVE.get(name, min)
        best = pick(q.value for _, q in qs)
        r0, q0 = next((r, q) for r, q in qs if q.value == best)
        self.q = q0
        self.sources = [r.source for r, _ in qs]
        self.raw = r0.value

    def __bool__(self) -> bool:
        return self.q is not None

    @property
    def v(self) -> float:
        return self.q.value  # type: ignore[union-attr]

    def conflict_note(self, pkg: str) -> str:
        vals = ", ".join(sorted({r.value for r in self.ratings}))
        return f"{pkg} documents give several values for {self.name} ({vals}); the one worse for this check was used"


class _Pkg:
    def __init__(self, tag: str, kind: str, ratings: list[Rating]):
        self.tag, self.kind = tag, kind
        self.by_name: dict[str, list[Rating]] = {}
        for r in ratings:
            if r.used and r.package == tag:
                self.by_name.setdefault(r.name, []).append(r)

    def get(self, *names: str) -> _Value | None:
        """The first of `names` this package states, or None."""
        for n in names:
            if n in self.by_name:
                val = _Value(self.by_name[n], n)
                if val:
                    return val
        return None

    def text(self, name: str) -> list[Rating]:
        return self.by_name.get(name, [])

    def out_voltage(self) -> _Value | None:
        return self.get(*{"transformer": ("secondary_voltage",), "ups": ("output_voltage", "voltage")}.get(
            self.kind, ("voltage",)))

    def in_voltage(self) -> _Value | None:
        return self.get(*{"transformer": ("primary_voltage",), "ups": ("input_voltage", "voltage")}.get(
            self.kind, ("voltage",)))


def _fmt_a(a: float) -> str:
    return f"{a:,.0f} A" if a < 10_000 else f"{a / 1000:,.1f} kA"


def _next_standard(a: float) -> int | None:
    return next((s for s in STANDARD_SIZES if s >= a - 1e-9), None)


# ---------------------------------------------------------------------------------------------------- sources


class _Fault:
    def __init__(self, nominal: float, worst: float, detail: str, assumptions: list[str], inputs: list[Source],
                 conflict: list[str]):
        self.nominal, self.worst, self.detail = nominal, worst, detail
        self.assumptions, self.inputs, self.conflict = assumptions, inputs, conflict


def _rated_current(p: _Pkg) -> tuple[float, str, list[Source], list[str], list[str]] | None:
    """Full-load current of a transformer or generator: (amps, how, sources, assumptions, conflicts)."""
    volts = p.out_voltage()
    if not volts:
        return None
    kva = p.get("kva")
    assumptions, conflicts = [], []
    srcs = list(volts.sources)
    if kva:
        va, how = kva.v, f"{kva.raw}"
        srcs += kva.sources
        conflicts += [kva.conflict_note(p.tag)] if kva.conflict else []
    elif p.kind == "generator" and (kw := p.get("kw")):
        pf_val = p.get("power_factor")
        pf = pf_val.v if pf_val else DEFAULT_GEN_PF
        if not pf_val:
            assumptions.append(f"{p.tag}: power factor {DEFAULT_GEN_PF} (generator industry rating basis; not stated)")
        else:
            srcs += pf_val.sources
        va, how = kw.v / pf, f"{kw.raw} / {pf:g} pf"
        srcs += kw.sources
        conflicts += [kw.conflict_note(p.tag)] if kw.conflict else []
    else:
        return None
    conflicts += [volts.conflict_note(p.tag)] if volts.conflict else []
    phases = p.get("phases")
    if phases and phases.v == 1:
        amps = va / volts.v
        how = f"{how} / {volts.raw}"
    else:
        amps = va / (math.sqrt(3) * volts.v)
        how = f"{how} / (sqrt3 x {volts.raw})"
    return amps, how, srcs, assumptions, conflicts


def _source_fault(p: _Pkg, opts: dict) -> _Fault | str:
    """Worst-case fault current at a transformer's or generator's output terminals, or why it cannot be computed."""
    rc = _rated_current(p)
    if rc is None:
        need = "kVA and secondary voltage" if p.kind == "transformer" else "kW or kVA and voltage"
        return f"{p.tag}: {need} not found in the documents"
    fla, how, srcs, assumptions, conflicts = rc
    motor = float(opts.get("motor_contribution_a") or 0)
    if p.kind == "transformer":
        z = p.get("impedance")
        if not z:
            return f"{p.tag}: percent impedance not found in the documents"
        srcs += z.sources
        conflicts += [z.conflict_note(p.tag)] if z.conflict else []
        tol_val = p.get("impedance_tolerance")
        tol = tol_val.v / 100 if tol_val else DEFAULT_Z_TOLERANCE
        if tol_val:
            srcs += tol_val.sources
        else:
            assumptions.append(f"{p.tag}: %Z tolerance +/-{DEFAULT_Z_TOLERANCE * 100:g} % (IEEE C57.12.00; not stated)")
        zpu, zmin = z.v / 100, z.v / 100 * (1 - tol)
        mva = opts.get("utility_fault_mva")
        if mva:
            zu = (fla * math.sqrt(3) * (p.out_voltage().v)) / (float(mva) * 1e6)  # utility on transformer base
            assumptions.append(f"utility available fault {mva:g} MVA at the transformer primary")
        else:
            zu = 0.0
            assumptions.append("infinite utility source at the transformer primary (worst case; give "
                               "utility_fault_mva to use the utility's figure)")
        nominal = fla / (zpu + zu) + motor
        worst = fla / (zmin + zu) + motor
        detail = (f"{p.tag} full-load current = {how} = {_fmt_a(fla)}; fault = FLA / Z = {_fmt_a(fla)} / "
                  f"{z.v:g} % = {_fmt_a(nominal - motor)} at nominal Z, {_fmt_a(worst - motor)} at the lowest Z in "
                  f"tolerance ({zmin * 100:.3g} %)")
    else:
        xd = p.get("subtransient_reactance")
        if not xd:
            return f"{p.tag}: subtransient reactance X\"d not found in the documents"
        srcs += xd.sources
        conflicts += [xd.conflict_note(p.tag)] if xd.conflict else []
        nominal = worst = fla / xd.v + motor
        assumptions.append(f"{p.tag}: symmetrical subtransient current FLA / X\"d, no DC offset, no tolerance on X\"d")
        detail = (f"{p.tag} rated current = {how} = {_fmt_a(fla)}; fault = FLA / X\"d = {_fmt_a(fla)} / "
                  f"{xd.v:g} pu = {_fmt_a(nominal - motor)}")
    if motor:
        detail += f"; plus {_fmt_a(motor)} motor contribution"
        assumptions.append(f"motor contribution {_fmt_a(motor)} as given")
    else:
        assumptions.append("no motor contribution included (give motor_contribution_a to add it)")
    return _Fault(nominal, worst, detail, assumptions, srcs, conflicts)


# ---------------------------------------------------------------------------------------------------- CHECK


class _Checks:
    def __init__(self):
        self.items: list[InterfaceCheck] = []

    def add(self, check: str, between: list[str], status: InterfaceStatus, detail: str, basis: str,
            assumptions: list[str] | None = None, inputs: list[Source] | None = None, conflicts: list[str] | None = None):
        if conflicts:
            detail += ". " + "; ".join(conflicts)
            if status == InterfaceStatus.PASS:
                status = InterfaceStatus.INVESTIGATE
        self.items.append(InterfaceCheck(check_id=f"IF-{len(self.items) + 1}", check=check, between=between,
                                         status=status, detail=detail, basis=basis, assumptions=assumptions or [],
                                         inputs=inputs or []))


def _match(checks: _Checks, check: str, src: _Pkg, load: _Pkg, a: _Value | None, b: _Value | None,
           what: str, basis: str, a_label: str = "output", b_label: str = "input") -> None:
    pair = [src.tag, load.tag]
    if not a or not b:
        missing = [f"{t.tag} {lbl}" for t, lbl, v in ((src, a_label, a), (load, b_label, b)) if not v]
        checks.add(check, pair, InterfaceStatus.INDETERMINATE, f"{what} not found for: {', '.join(missing)}", basis)
        return
    ok = abs(a.v - b.v) <= abs(b.v) * VOLT_TOL
    conflicts = [v.conflict_note(t.tag) for t, v in ((src, a), (load, b)) if v.conflict]
    checks.add(check, pair, InterfaceStatus.PASS if ok else InterfaceStatus.FAIL,
               f"{src.tag} {a_label} {a.raw} vs {load.tag} {b_label} {b.raw}: {'match' if ok else 'MISMATCH'}",
               basis, inputs=a.sources + b.sources, conflicts=conflicts)


def _available_fault(tag: str, pkgs: dict[str, _Pkg], upstream: dict[str, list[str]], src_fault: dict,
                     seen: frozenset = frozenset()) -> tuple[_Fault | None, list[str]]:
    """Worst-case fault at a package's line terminals: the highest any upstream path can deliver (no cable impedance).
    Returns (fault, reasons it could not be computed)."""
    if tag in seen:
        return None, [f"loop in the links at {tag}"]
    best, why = None, []
    for up in upstream.get(tag, []):
        p = pkgs[up]
        if p.kind in SOURCES:
            f = src_fault[up]
            if isinstance(f, str):
                why.append(f)
                continue
        else:
            f, w = _available_fault(up, pkgs, upstream, src_fault, seen | {tag})
            why += w
            if f is None:
                continue
        if best is None or f.worst > best.worst:
            best = f
    if not upstream.get(tag):
        why.append(f"{tag} has no source linked to it")
    return best, why


def run_checks(pkgs: dict[str, _Pkg], links: list[tuple[str, str]], opts: dict) -> tuple[list[InterfaceCheck],
                                                                                          dict[str, float | None]]:
    checks = _Checks()
    upstream: dict[str, list[str]] = {}
    for a, b in links:
        upstream.setdefault(b, []).append(a)
    src_fault = {t: _source_fault(p, opts) for t, p in pkgs.items() if p.kind in SOURCES}

    # --- per link: voltage, phases, frequency, capacity, transformer secondary protection
    for a, b in links:
        src, load = pkgs[a], pkgs[b]
        _match(checks, "voltage_match", src, load, src.out_voltage(), load.in_voltage(), "voltage",
               "source output voltage must equal the load's rated input voltage")
        if load.kind == "ups" and load.get("bypass_voltage"):
            _match(checks, "bypass_voltage_match", src, load, src.out_voltage(), load.get("bypass_voltage"),
                   "voltage", "a UPS bypass input fed from this source must match its voltage", b_label="bypass input")
        for name, what in (("phases", "phases"), ("frequency", "frequency")):
            sa, lb = src.get(name), load.get(name)
            if sa and lb:
                _match(checks, f"{name}_match", src, load, sa, lb, what, f"source and load {what} must match")
        if src.kind in SOURCES:
            rc = _rated_current(src)
            cap = load.get("main_device", "rated_current", "bus_ampacity")
            basis = "the load's ampere rating should carry the source's full output"
            if rc is None or not cap:
                miss = [] if rc else [f"{a} rating/voltage"]
                miss += [] if cap else [f"{b} ampere rating"]
                checks.add("capacity", [a, b], InterfaceStatus.INDETERMINATE, f"not found: {', '.join(miss)}", basis)
            else:
                fla, how, srcs, asm, conf = rc
                conf = conf + ([cap.conflict_note(b)] if cap.conflict else [])
                ok = cap.v >= fla * (1 - VOLT_TOL)
                status = InterfaceStatus.PASS if ok else (InterfaceStatus.FAIL if load.kind == "ats"
                                                          else InterfaceStatus.INVESTIGATE)
                detail = (f"{a} full-load current {how} = {_fmt_a(fla)}; {b} {cap.name.replace('_', ' ')} {cap.raw}"
                          + ("" if ok else " is below it: the source cannot be used to its rating"))
                checks.add("capacity", [a, b], status, detail,
                           basis + ("; a transfer switch must carry the full generator output" if load.kind == "ats"
                                    else ""), asm, srcs + cap.sources, conf)
            if src.kind == "transformer" and load.kind in ("switchboard", "panelboard", "switchgear"):
                main = load.get("main_device")
                basis = ("NEC 450.3(B): secondary overcurrent protection at no more than 125 % of the transformer's "
                         "rated secondary current; the next higher standard rating (240.6(A)) is permitted")
                if rc is None or not main:
                    checks.add("secondary_protection", [a, b], InterfaceStatus.INDETERMINATE,
                               "transformer rating or board main device rating not found", basis)
                else:
                    fla, how, srcs, asm, conf = rc
                    conf = conf + ([main.conflict_note(b)] if main.conflict else [])
                    limit = _next_standard(1.25 * fla)
                    if limit is None:
                        checks.add("secondary_protection", [a, b], InterfaceStatus.INDETERMINATE,
                                   f"125 % of {_fmt_a(fla)} is above the largest standard rating", basis)
                    else:
                        ok = main.v <= limit + 1e-9
                        checks.add("secondary_protection", [a, b],
                                   InterfaceStatus.PASS if ok else InterfaceStatus.FAIL,
                                   f"125 % x {_fmt_a(fla)} = {_fmt_a(1.25 * fla)}, next standard size {limit:,} A; "
                                   f"{b} main {main.raw} {'is within' if ok else 'EXCEEDS'} it", basis, asm,
                                   srcs + main.sources, conf)

    # --- per package: bus vs main, fault duty, ground-fault protection
    available: dict[str, float | None] = {}
    for tag, p in pkgs.items():
        if p.kind in ("switchboard", "panelboard", "switchgear"):
            bus, main = p.get("bus_ampacity"), p.get("main_device")
            if bus and main:
                ok = bus.v >= main.v * (1 - VOLT_TOL)
                checks.add("bus_vs_main", [tag], InterfaceStatus.PASS if ok else InterfaceStatus.FAIL,
                           f"{tag} bus {bus.raw} vs main device {main.raw}", "the bus must carry the main device's "
                           "rating", inputs=bus.sources + main.sources,
                           conflicts=[v.conflict_note(tag) for v in (bus, main) if v.conflict])
        if p.kind in SOURCES:
            continue
        fault, why = _available_fault(tag, pkgs, upstream, src_fault)
        available[tag] = round(fault.worst) if fault else None
        basis = ("NEC 110.10 / 110.24: equipment short-circuit (or withstand) rating must be at least the available "
                 "fault current at its line terminals")
        sccr = p.get("sccr")
        if fault is None or not sccr:
            miss = list(dict.fromkeys(why)) if fault is None else []
            miss += [] if sccr else [f"{tag} short-circuit/withstand rating not found in the documents"]
            checks.add("fault_duty", [tag], InterfaceStatus.INDETERMINATE, "; ".join(miss), basis)
            continue
        conf = fault.conflict + ([sccr.conflict_note(tag)] if sccr.conflict else [])
        if sccr.v >= fault.worst:
            status, verdict = InterfaceStatus.PASS, "covers the worst case"
        elif sccr.v < fault.nominal:
            status, verdict = InterfaceStatus.FAIL, "is BELOW the fault current even at nominal impedance"
        else:
            status, verdict = InterfaceStatus.INVESTIGATE, ("covers nominal impedance but not the low end of the "
                                                            "tolerance: needs a short-circuit study with the "
                                                            "transformer's tested %Z and the utility's fault figure")
        checks.add("fault_duty", [tag], status,
                   f"{fault.detail}. {tag} rating {sccr.raw} {verdict}", basis, fault.assumptions,
                   fault.inputs + sccr.sources, conf)

        if p.kind in ("switchboard", "switchgear"):
            main, volts = p.get("main_device"), p.in_voltage()
            if main and volts and main.v >= 1000 and 150 * math.sqrt(3) < volts.v <= 1000:
                gfp = p.text("ground_fault_protection")
                wye = bool(re.search(r"\d\s*(?:y|/)\s*\d", volts.raw.lower()))
                basis = ("NEC 230.95: ground-fault protection of equipment on each service disconnect rated 1000 A "
                         "or more on a solidly grounded wye service of more than 150 V to ground, not more than "
                         "1000 V phase-to-phase")
                asm = [] if wye else [f"{tag}: assumed solidly grounded wye (voltage stated as {volts.raw})"]
                if gfp:
                    checks.add("ground_fault_protection", [tag], InterfaceStatus.PASS,
                               f"{tag} main {main.raw} at {volts.raw}; ground-fault protection stated",
                               basis, asm, [r.source for r in gfp] + main.sources)
                else:
                    checks.add("ground_fault_protection", [tag], InterfaceStatus.INVESTIGATE,
                               f"{tag} main {main.raw} at {volts.raw}; no ground-fault protection stated. Required "
                               "if this board is the service disconnect", basis, asm, main.sources + volts.sources)
    return checks.items, available


# ---------------------------------------------------------------------------------------------------- DECIDE

NOT_CHECKED = [
    "cable and busway impedance (ignored: fault current shown is the worst case)",
    "selective coordination and arc-flash (need a full study with device curves)",
    "feeder breaker sizing for each load (feeder devices are not in the package documents)",
    "physical fit: footprint, entry, weights, clearances",
]


def check_interfaces(packages: list[dict], docs: dict[str, list[Document]], links: list[list[str]], llm: LLM,
                     *, utility_fault_mva: float | None = None, motor_contribution_a: float | None = None,
                     ratings: list[Rating] | None = None) -> Envelope:
    """packages: [{"tag": "XFMR-1", "kind": "transformer"}, ...]; docs: tag -> loaded documents; links: [[source,
    load], ...]. ratings: reuse a previous run's ratings to skip reading (then docs can be empty)."""
    t0 = time.perf_counter()
    mark = llm.usage.mark()
    kinds = {p["tag"]: p["kind"] for p in packages}
    bad = [t for t, k in kinds.items() if k not in KINDS]
    unknown = sorted({t for pair in links for t in pair} - set(kinds))
    if bad or unknown or any(len(pair) != 2 for pair in links):
        msg = (f"unknown kind for {bad} (use one of {list(KINDS)}); " if bad else "") + \
              (f"links name packages not listed: {unknown}; " if unknown else "") + \
              ("each link is [source, load]" if any(len(pair) != 2 for pair in links) else "")
        return Envelope(specialist=SPECIALIST, result={"error": msg.strip("; ")}, confidence=0.0, needs_human=True,
                        human_review_reasons=[msg.strip("; ")], meta=_meta(llm, t0, mark))
    if ratings is None:
        ratings = []
        try:
            for tag in kinds:
                if docs.get(tag):
                    ratings += read_package(tag, kinds[tag], docs[tag], llm)
        except LLMRefusal as e:
            return Envelope(specialist=SPECIALIST, result={"error": str(e)}, confidence=0.0, needs_human=True,
                            human_review_reasons=[str(e)], meta=_meta(llm, t0, mark))
    pkgs = {t: _Pkg(t, k, ratings) for t, k in kinds.items()}
    opts = {"utility_fault_mva": utility_fault_mva, "motor_contribution_a": motor_contribution_a}
    checks, available = run_checks(pkgs, [(a, b) for a, b in links], opts)

    summary = {s.value: 0 for s in InterfaceStatus}
    for c in checks:
        summary[c.status.value] += 1
    if summary["fail"]:
        decision = "conflict"
    elif summary["investigate"]:
        decision = "investigate"
    elif summary["indeterminate"] or not checks:
        decision = "incomplete"
    else:
        decision = "coordinated"
    report = InterfaceReport(packages=kinds, links=[list(x) for x in links], ratings=ratings,
                             available_fault_a=available, checks=checks, summary=summary, decision=decision,
                             not_checked=NOT_CHECKED)
    reasons = [f"{c.check_id} {c.check} {'/'.join(c.between)}: {c.status.value}. {c.detail}"
               for c in checks if c.status != InterfaceStatus.PASS]
    dropped = [r for r in ratings if not r.used]
    reasons += [f"{r.package} {r.name} '{r.value}': {r.note}" for r in dropped]
    used = [r.source for r in ratings if r.used]
    conf = 0.9 if checks else 0.3
    if summary["indeterminate"]:
        conf -= min(0.4, 0.1 * summary["indeterminate"])
    if dropped:
        conf -= min(0.2, 0.05 * len(dropped))
    return Envelope(specialist=SPECIALIST, result=report.model_dump(mode="json"), sources=used,
                    confidence=round(max(conf, 0.1), 2), needs_human=bool(reasons), human_review_reasons=reasons,
                    meta=_meta(llm, t0, mark))


def _meta(llm: LLM, t0: float, mark) -> RunMeta:
    u = llm.usage.since(mark)
    return RunMeta(model=u.model, input_tokens=u.input_tokens, output_tokens=u.output_tokens, cost_usd=u.cost_usd,
                   latency_s=round(time.perf_counter() - t0, 2), llm_calls=u.calls)

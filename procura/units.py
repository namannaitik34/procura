"""Deterministic unit normalisation and value comparison.

The LLM reads documents; this module does the arithmetic. "65 kA", "65,000 A",
"65kAIC" and "65 kA SCCR" all become 65000 amperes, so a numeric requirement is
checked by code, not by the model's opinion.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# unit token (lower-case) -> (dimension, multiplier to base unit)
_UNITS: dict[str, tuple[str, float]] = {
    # current (A)
    "a": ("current", 1), "amp": ("current", 1), "amps": ("current", 1), "ampere": ("current", 1),
    "amperes": ("current", 1), "ka": ("current", 1e3), "kaic": ("current", 1e3),
    "ka sccr": ("current", 1e3), "kair": ("current", 1e3),
    # voltage (V)
    "v": ("voltage", 1), "vac": ("voltage", 1), "volt": ("voltage", 1), "volts": ("voltage", 1),
    "kv": ("voltage", 1e3),
    # apparent / real power (VA, W)
    "va": ("apparent_power", 1), "kva": ("apparent_power", 1e3), "mva": ("apparent_power", 1e6),
    "w": ("power", 1), "kw": ("power", 1e3), "mw": ("power", 1e6),
    # frequency
    "hz": ("frequency", 1),
    # length (mm)
    "mm": ("length", 1), "cm": ("length", 10), "m": ("length", 1000),
    "in": ("length", 25.4), "inch": ("length", 25.4), "inches": ("length", 25.4), '"': ("length", 25.4),
    "ft": ("length", 304.8), "feet": ("length", 304.8),
    # mass (kg)
    "kg": ("mass", 1), "lb": ("mass", 0.45359237), "lbs": ("mass", 0.45359237),
    # temperature (C)
    "c": ("temperature_c", 1), "deg c": ("temperature_c", 1),
    # ratio
    "%": ("percent", 1),
    # sound pressure level (A-weighted). Listed so "75 dBA at 7 m" compares the sound level, not the distance.
    "dba": ("sound_dba", 1), "db(a)": ("sound_dba", 1), "dB(A)": ("sound_dba", 1),
    # time (weeks)
    "week": ("time_weeks", 1), "weeks": ("time_weeks", 1), "wk": ("time_weeks", 1), "wks": ("time_weeks", 1),
    "day": ("time_weeks", 1 / 7), "days": ("time_weeks", 1 / 7),
}

# longest unit tokens first so "ka sccr" wins over "ka", "kva" over "va"
_UNIT_ALT = "|".join(re.escape(u) for u in sorted(_UNITS, key=len, reverse=True))
_QTY = re.compile(
    rf"(?P<num>\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*(?:y/\d+\s*)?(?:°\s*)?(?P<unit>{_UNIT_ALT})(?![a-z])",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Quantity:
    value: float  # in base unit
    dimension: str
    raw: str


def parse_quantities(text: str) -> list[Quantity]:
    if not text:
        return []
    t = text.replace("°", "°").replace("–", "-")
    out: list[Quantity] = []
    for m in _QTY.finditer(t):
        unit = re.sub(r"\s+", " ", m.group("unit").lower())
        dim, mult = _UNITS[unit]
        num = float(m.group("num").replace(",", ""))
        out.append(Quantity(num * mult, dim, m.group(0)))
    return out


def parse_quantity(text: str) -> Quantity | None:
    q = parse_quantities(text)
    return q[0] if q else None


_MONEY = re.compile(
    r"(?:(?P<cur>usd|us\$|\$)\s*)(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*(?P<mult>k|m|mm|million|thousand)?(?![a-z])"
    r"|(?P<num2>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*(?P<mult2>k|m|mm|million|thousand)?\s*(?:usd|dollars)(?![a-z])",
    re.IGNORECASE,
)
_MULT = {None: 1, "k": 1e3, "thousand": 1e3, "m": 1e6, "mm": 1e6, "million": 1e6}


def parse_money_all(text: str | None) -> list[float]:
    """All currency amounts in a string, in dollars. Needs a $ / USD marker so bare numbers are never money."""
    if not text:
        return []
    out = []
    for m in _MONEY.finditer(text):
        num = m.group("num") or m.group("num2")
        mult = (m.group("mult") or m.group("mult2") or "").lower() or None
        out.append(float(num.replace(",", "")) * _MULT[mult])
    return out


def parse_money(text: str | None) -> float | None:
    vals = parse_money_all(text)
    return vals[0] if vals else None


def money_in_text(amount: float, text: str | None, tol: float = 0.5) -> bool:
    return any(abs(v - amount) <= tol for v in parse_money_all(text))


_WEEKS = re.compile(r"(\d+(?:\.\d+)?)\s*(?:-|to|–)\s*(\d+(?:\.\d+)?)\s*(weeks?|wks?)|(\d+(?:\.\d+)?)\s*(weeks?|wks?)", re.I)


def parse_week_range(text: str | None) -> tuple[float, float] | None:
    """'38-42 weeks' -> (38, 42); '30 weeks' -> (30, 30)."""
    if not text:
        return None
    m = _WEEKS.search(text)
    if not m:
        return None
    if m.group(1):
        return float(m.group(1)), float(m.group(2))
    v = float(m.group(4))
    return v, v


@dataclass
class Comparison:
    ok: bool | None  # None = could not compare deterministically
    detail: str


def compare(required: str | None, operator: str, submitted: str | None, rel_tol: float = 0.005) -> Comparison:
    """Compare a submitted value against a requirement using normalised units."""
    if operator not in {">=", "<=", "=="}:
        return Comparison(None, f"operator '{operator}' is not numeric")
    rq, sq = parse_quantity(required or ""), parse_quantity(submitted or "")
    if rq is None or sq is None:
        return Comparison(None, "value could not be parsed into a quantity with units")
    if rq.dimension != sq.dimension:
        return Comparison(None, f"unit mismatch: required {rq.dimension}, submitted {sq.dimension}")
    r, s = rq.value, sq.value
    tol = abs(r) * rel_tol
    if operator == ">=":
        ok = s >= r - tol
    elif operator == "<=":
        ok = s <= r + tol
    else:
        ok = abs(s - r) <= tol
    return Comparison(ok, f"submitted {sq.raw} ({s:g}) {operator} required {rq.raw} ({r:g}) -> {'pass' if ok else 'fail'}")

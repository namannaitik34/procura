"""Comparisons that code does better than a model: tolerance windows and enclosure types.

The blind transformer and UPS runs (2026-12-07) showed two kinds of confident wrong "deviates":
  * a wider operating window called a deviation: an input range of +10%/-15% against "plus or minus 10 percent"
    covers the required window, it does not miss it;
  * a better enclosure called a deviation: NEMA 3R against "indoor: Type 2", where 3R gives every protection Type 2
    gives.
Each check returns True (met), False (not met) or None (cannot decide; the model's verdict stands, see compliance.py).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_N = r"\d+(?:\.\d+)?"
_PM = r"(?:±|\+/-|\+-|plus\s+or\s+minus)"
_PCT = r"\s*(?:%|percent|per\s*cent)"

# --------------------------------------------------------------------------------------------- tolerance windows


@dataclass
class Window:
    up: float          # how far above nominal
    down: float        # how far below nominal (positive number)
    unit: str          # "%" or an absolute unit ("V", "Hz")
    nominal: float | None = None

    def absolute(self) -> tuple[float, float] | None:
        if self.unit == "%":
            if self.nominal is None:
                return None
            return self.nominal * (1 - self.down / 100), self.nominal * (1 + self.up / 100)
        if self.nominal is None:
            return None
        return self.nominal - self.down, self.nominal + self.up


@dataclass
class Range:
    lo: float
    hi: float
    unit: str


_SYM_PCT = re.compile(rf"{_PM}\s*({_N}){_PCT}", re.I)
_ASYM_PCT = re.compile(rf"\+\s*({_N})\s*%?\s*/\s*[-−–]\s*({_N}){_PCT}", re.I)
_SYM_ABS = re.compile(rf"(?:({_N})\s*([A-Za-z]+)\W{{0,3}}\s*)?{_PM}\s*({_N})\s*([A-Za-z]+)", re.I)
_RANGE = re.compile(rf"({_N})\s*(?:-|–|to)\s*({_N})\s*([A-Za-z]+)", re.I)
_UNITS = {"v": "V", "volt": "V", "volts": "V", "vac": "V", "hz": "Hz", "hertz": "Hz"}

# what the window is about: one the equipment must ACCEPT (an input range) is met by a wider one; one the equipment
# must STAY WITHIN (regulation, distortion) is met by a narrower one
_ACCEPT = re.compile(r"\b(input|operating\s+range|range|window|walk[- ]?in|bypass\s+(?:voltage|frequency))\b", re.I)
_STAY = re.compile(r"\b(regulation|distortion|thd|accuracy|unbalance|deviation|variation|transient|stability|"
                   r"output|displacement|ripple)\b", re.I)


def _unit(u: str) -> str | None:
    return _UNITS.get(u.lower())


def required_window(text: str) -> Window | None:
    if m := _ASYM_PCT.search(text):
        return Window(float(m.group(1)), float(m.group(2)), "%")
    if m := _SYM_PCT.search(text):
        return Window(float(m.group(1)), float(m.group(1)), "%")
    if (m := _SYM_ABS.search(text)) and (u := _unit(m.group(4))):
        nominal = float(m.group(1)) if m.group(1) and _unit(m.group(2) or "") == u else None
        return Window(float(m.group(3)), float(m.group(3)), u, nominal)
    return None


def offered_windows(text: str) -> list[Window | Range]:
    out: list[Window | Range] = [Window(float(m.group(1)), float(m.group(2)), "%") for m in _ASYM_PCT.finditer(text)]
    if not out:
        out = [Window(float(m.group(1)), float(m.group(1)), "%") for m in _SYM_PCT.finditer(text)]
    if not out:
        out = [Range(float(m.group(1)), float(m.group(2)), u) for m in _RANGE.finditer(text) if (u := _unit(m.group(3)))]
    return out


def window_direction(req_text: str, attribute: str = "") -> str | None:
    """The attribute decides when it is clear ('output voltage regulation'); the full text only when it is not, since
    a regulation paragraph can mention 'full range of DC input'."""
    for s in (attribute, f"{attribute} {req_text}"):
        stay, accept = bool(_STAY.search(s)), bool(_ACCEPT.search(s))
        if stay and not accept:
            return "within"
        if accept and not stay:
            return "contain"
    return None


def _one(req: Window, off: Window | Range, direction: str) -> bool | None:
    if isinstance(off, Window) and off.unit == req.unit and (req.unit == "%" or off.nominal == req.nominal):
        if direction == "contain":
            return off.up >= req.up - 1e-9 and off.down >= req.down - 1e-9
        return off.up <= req.up + 1e-9 and off.down <= req.down + 1e-9
    want = req.absolute()
    if isinstance(off, Range) and want and off.unit == req.unit:
        lo, hi = want
        if direction == "contain":
            return off.lo <= lo + 1e-9 and off.hi >= hi - 1e-9
        return off.lo >= lo - 1e-9 and off.hi <= hi + 1e-9
    return None


def check_window(req_text: str, attribute: str, submitted: str | None) -> tuple[bool | None, str]:
    """Is the submitted window enough? None when the requirement is not a window or the units cannot be lined up."""
    req = required_window(req_text)
    direction = window_direction(req_text, attribute)
    if req is None or direction is None or not submitted:
        return None, ""
    offers = offered_windows(submitted)
    results = [_one(req, o, direction) for o in offers]
    if not results or any(r is None for r in results):
        return None, "tolerance window could not be compared (no nominal value to line the units up)"
    ok = all(results)
    if not ok and any(results):
        return None, "the submittal gives several windows (by model or voltage); some meet the requirement, some do not"
    need = (f"+{req.up:g}/-{req.down:g} {req.unit}" if req.up != req.down else f"±{req.up:g} {req.unit}")
    verb = {("contain", True): "covers", ("contain", False): "does not cover",
            ("within", True): "stays within", ("within", False): "does not stay within"}[(direction, ok)]
    return ok, f"tolerance window: the submitted {submitted.strip()[:60]} {verb} the required {need}"


def is_window(req_text: str, attribute: str = "") -> bool:
    return required_window(req_text) is not None and window_direction(req_text, attribute) is not None


# --------------------------------------------------------------------------------------------- enclosure types

# Protection each NEMA 250 type gives (NEMA 250 comparison tables, summarised). A type meets another when it gives
# every protection the other gives.
_BASE = {"access", "falling_dirt"}
_T: dict[str, set[str]] = {"1": _BASE, "2": _BASE | {"dripping"}}
_T["3R"] = _T["2"] | {"rain", "ice"}
_T["3"] = _T["3R"] | {"windblown_dust"}
_T["3S"] = _T["3"] | {"ice_operable"}
_T["4"] = _T["3"] | {"hosedown", "settling_dust", "circulating_dust"}
_T["4X"] = _T["4"] | {"corrosion"}
_T["5"] = _T["2"] | {"settling_dust"}
_T["6"] = _T["4"] | {"submersion"}
_T["6P"] = _T["6"] | {"prolonged_submersion", "corrosion"}
_T["12"] = _T["2"] | {"settling_dust", "circulating_dust", "oil"}
_T["12K"] = _T["12"]
_T["13"] = _T["12"] | {"oil_spray"}
for _k in ("3R", "3", "3S"):
    _T[_k + "X"] = _T[_k] | {"corrosion"}

_TYPE = re.compile(r"\b(?:NEMA\s*(?:250\s*,?\s*)?(?:Type\s*)?|Type\s*)(\d{1,2}[A-Z]{0,2})(?![\w])", re.I)


def enclosure_types(text: str) -> list[str]:
    out = []
    for m in _TYPE.finditer(text or ""):
        t = m.group(1).upper()
        if t in _T and t not in out:
            out.append(t)
    return out


def check_enclosure(req_text: str, submitted: str | None, quote: str | None) -> tuple[bool | None, str]:
    need = enclosure_types(req_text)
    if len(need) != 1:
        return None, ""  # none named, or one per location ("indoor Type 2, outdoor 3R"): not one requirement to check
    offered = enclosure_types(submitted or "") or enclosure_types(quote or "")
    if not offered:
        return None, ""
    oks = [_T[o] >= _T[need[0]] for o in offered]
    if any(oks) and not all(oks):
        return None, "several enclosure types offered; some meet the required type, some do not"
    ok = all(oks)
    return ok, (f"enclosure: NEMA {'/'.join(offered)} {'gives every protection of' if ok else 'does not give every protection of'}"
                f" the required NEMA Type {need[0]} (NEMA 250)")


# --------------------------------------------------------------------------------------------- options

_OPTION = re.compile(r"\b(available|optional|options?|upon\s+request|on\s+request|can\s+be\s+(?:supplied|provided|"
                     r"furnished)|at\s+extra\s+cost)\b", re.I)


def option_only(req_text: str, quote: str | None) -> bool:
    """The evidence offers the feature as an option ('available', 'optional'), and the requirement does not itself
    ask only for availability. An option is not a standard feature: a person must confirm it is included."""
    return bool(quote and _OPTION.search(quote) and not _OPTION.search(req_text))

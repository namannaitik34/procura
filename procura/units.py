"""Deterministic unit normalisation and value comparison, for documents in many languages.

The LLM reads documents; this module does the arithmetic. "65 kA", "65,000 A", "65 000 A", "65.000 A" (in a German
document), "65 кА" and "65kAIC" all become 65000 amperes, so a numeric requirement is checked by code, not by the
model's opinion.

Number formats: English "1,250.5" is the default. Documents that write decimals with a comma (German, French,
Russian, Ukrainian, Spanish, Italian, Polish, Dutch...) are detected by `guess_decimal` and parsed as "1.250,5" or
"1 250,5". Ambiguous "65,000" stays English (65000) unless the document is known to use decimal commas.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# unit token (lower-case) -> (dimension, multiplier to base unit)
_UNITS: dict[str, tuple[str, float]] = {
    # current (A)
    "a": ("current", 1), "amp": ("current", 1), "amps": ("current", 1), "ampere": ("current", 1),
    "amperes": ("current", 1), "ka": ("current", 1e3), "kaic": ("current", 1e3),
    "ka sccr": ("current", 1e3), "kair": ("current", 1e3), "ка": ("current", 1e3),
    # voltage (V)
    "v": ("voltage", 1), "vac": ("voltage", 1), "volt": ("voltage", 1), "volts": ("voltage", 1),
    "kv": ("voltage", 1e3), "кв": ("voltage", 1e3),
    # apparent / real power (VA, W)
    "va": ("apparent_power", 1), "kva": ("apparent_power", 1e3), "mva": ("apparent_power", 1e6),
    "ква": ("apparent_power", 1e3), "кв·а": ("apparent_power", 1e3), "кв*а": ("apparent_power", 1e3),
    "мва": ("apparent_power", 1e6), "мв·а": ("apparent_power", 1e6),
    "w": ("power", 1), "kw": ("power", 1e3), "mw": ("power", 1e6), "kwe": ("power", 1e3), "mwe": ("power", 1e6),
    "вт": ("power", 1), "квт": ("power", 1e3), "мвт": ("power", 1e6),
    # frequency
    "hz": ("frequency", 1), "гц": ("frequency", 1),
    # length (mm)
    "mm": ("length", 1), "cm": ("length", 10), "m": ("length", 1000),
    "мм": ("length", 1), "см": ("length", 10), "м": ("length", 1000),
    "in": ("length", 25.4), "inch": ("length", 25.4), "inches": ("length", 25.4), '"': ("length", 25.4),
    "ft": ("length", 304.8), "feet": ("length", 304.8),
    # speed (m/s), e.g. an engine's piston speed
    "ft/min": ("speed", 0.00508), "fpm": ("speed", 0.00508), "m/min": ("speed", 1 / 60), "m/s": ("speed", 1),
    "ft/s": ("speed", 0.3048),
    # mass (kg)
    "kg": ("mass", 1), "lb": ("mass", 0.45359237), "lbs": ("mass", 0.45359237), "кг": ("mass", 1),
    # temperature (C)  ("°С" written with a Cyrillic С is folded to "°C" before parsing)
    "c": ("temperature_c", 1), "deg c": ("temperature_c", 1),
    # ratio
    "%": ("percent", 1),
    # sound pressure level (A-weighted). Listed so "75 dBA at 7 m" compares the sound level, not the distance.
    "dba": ("sound_dba", 1), "db(a)": ("sound_dba", 1), "дба": ("sound_dba", 1), "дб(а)": ("sound_dba", 1),
}

# Durations, in weeks. Lead times, warranties and validity periods in the main construction-market languages.
_WEEK = 1.0
_DAY = 1 / 7
_MONTH = 365.25 / 12 / 7
_YEAR = 365.25 / 7
_DURATIONS: dict[float, list[str]] = {
    _WEEK: ["week", "weeks", "wk", "wks", "woche", "wochen", "wo", "semaine", "semaines", "semana", "semanas",
            "settimana", "settimane", "tydzień", "tygodnie", "tygodni", "tyg", "weken",
            "неделя", "недели", "недель", "нед", "тиждень", "тижні", "тижнів", "тиж"],
    _DAY: ["day", "days", "tag", "tage", "tagen", "jour", "jours", "día", "días", "dia", "dias", "giorno", "giorni",
           "dzień", "dni", "dag", "dagen", "день", "дня", "дней", "дн", "дні", "днів"],
    _MONTH: ["month", "months", "mo", "mos", "monat", "monate", "monaten", "mois", "mes", "meses", "mese", "mesi",
             "miesiąc", "miesiące", "miesięcy", "maand", "maanden", "месяц", "месяца", "месяцев", "мес",
             "місяць", "місяці", "місяців", "міс"],
    _YEAR: ["year", "years", "yr", "yrs", "jahr", "jahre", "jahren", "an", "ans", "année", "années", "año", "años",
            "anno", "anni", "rok", "lata", "lat", "jaar", "jaren", "год", "года", "лет", "рік", "роки", "років"],
}
for _mult, _words in _DURATIONS.items():
    for _w in _words:
        _UNITS[_w] = ("time_weeks", _mult)
_WEEK_WORDS = sorted((w for w, (d, _) in _UNITS.items() if d == "time_weeks"), key=len, reverse=True)

# Cyrillic single-letter units are matched only in capitals (А = ampere, В = volt): the lower-case letters are
# common words in Russian/Ukrainian ("а" = and, "в" = in).
_CASE_SENSITIVE = {"А": ("current", 1), "В": ("voltage", 1)}

# A number in any common format: 1250 | 1,250 | 1.250 | 1 250 | 1'250 | 1250,5 | 1.250,5 | 1,250.5 | 12,50,000 (India)
_NUM = (r"\d{1,2}(?:,\d{2})+,\d{3}(?:\.\d+)?"
        r"|\d{1,3}(?:[   '’.,]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?")
_LETTER_AFTER = r"(?![^\W\d_])(?!\s*/\s*[^\W\d_])"  # not into another word, and not "per" something: "2,126 ft/min"
# is a speed, never 2,126 ft
_UNIT_ALT = "|".join(re.escape(u) for u in sorted(_UNITS, key=len, reverse=True))
_QTY = re.compile(
    rf"(?P<num>{_NUM})\s*(?:y/\d+\s*)?(?:°\s*)?(?:(?P<unit>{_UNIT_ALT})|(?-i:(?P<cs>[АВ])))\.?{_LETTER_AFTER}",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Quantity:
    value: float  # in base unit
    dimension: str
    raw: str


# ---------------------------------------------------------------------------------------------------- numbers
_COMMA_DECIMAL_WORDS = re.compile(
    r"\b(und|der|die|das|mit|nicht|für|ist|bei|nach|eine|wird|sind|zur|"
    r"et|les|des|une|avec|pour|dans|sur|est|y|los|las|con|para|del|il|della|delle|per|nel|"
    r"oraz|się|jest|dla|nie|het|een|van|voor|niet)\b", re.IGNORECASE)


def guess_decimal(text: str | None) -> str | None:
    """',' if the text writes decimals with a comma (European style), '.' if with a dot, None if it can't tell."""
    if not text:
        return None
    t = unicodedata.normalize("NFKC", text)
    comma = len(re.findall(r"\d,\d{1,2}(?!\d)", t)) + 2 * len(re.findall(r"\d{1,3}(?:\.\d{3})+,\d", t))
    dot = len(re.findall(r"\d\.\d{1,2}(?!\d)", t)) + 2 * len(re.findall(r"\d{1,3}(?:,\d{3})+\.\d", t))
    if comma > dot:
        return ","
    if dot > comma:
        return "."
    # no decimals either way: Cyrillic or common words of comma-decimal languages tip it
    if re.search(r"[Ѐ-ӿ]", t) or len(_COMMA_DECIMAL_WORDS.findall(t)) >= 5:
        return ","
    return None


def to_float(s: str, decimal: str | None = None, money: bool = False) -> float:
    """'1,250.5' / '1.250,5' / '1 250,5' / "1'250" / '12,50,000' -> float. `decimal` is the document's decimal
    mark if known. For money, one separator followed by exactly three digits is always thousands ('€ 18.000')."""
    s = s.replace(" ", " ").replace(" ", " ").replace("’", "'")
    s = re.sub(r"(?<=\d)[ '](?=\d{3}(?!\d))", "", s)
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
    elif "," in s:
        parts = s.split(",")
        dec = "." if len(parts) > 2 or (len(parts[1]) == 3 and (money or decimal != ",")) else ","
    elif "." in s:
        parts = s.split(".")
        dec = "," if len(parts) > 2 or (len(parts[1]) == 3 and (money or decimal == ",")) else "."
    else:
        dec = "."
    s = s.replace(".", "").replace(",", ".") if dec == "," else s.replace(",", "")
    return float(s)


def _prep(text: str) -> str:
    t = unicodedata.normalize("NFKC", text)
    return t.replace("–", "-").replace("−", "-").replace("°С", "°C").replace("° С", "°C")


# ---------------------------------------------------------------------------------------------------- quantities
def parse_quantities(text: str, decimal: str | None = None) -> list[Quantity]:
    if not text:
        return []
    out: list[Quantity] = []
    for m in _QTY.finditer(_prep(text)):
        if m.group("cs"):
            dim, mult = _CASE_SENSITIVE[m.group("cs")]
        else:
            unit = re.sub(r"\s+", " ", m.group("unit").lower())
            dim, mult = _UNITS[unit]
        try:
            num = to_float(m.group("num"), decimal)
        except ValueError:
            continue
        out.append(Quantity(num * mult, dim, m.group(0).strip()))
    return out


def parse_quantity(text: str, decimal: str | None = None) -> Quantity | None:
    q = parse_quantities(text, decimal)
    return q[0] if q else None


# ---------------------------------------------------------------------------------------------------- money
# currency marker -> ISO code. Symbols, codes and the common words in the main construction-market languages.
_CURRENCIES: dict[str, str] = {
    "$": "USD", "us$": "USD", "usd": "USD", "dollars": "USD", "dollar": "USD",
    "€": "EUR", "eur": "EUR", "euro": "EUR", "euros": "EUR", "евро": "EUR", "євро": "EUR",
    "£": "GBP", "gbp": "GBP", "₹": "INR", "inr": "INR", "rs": "INR", "rs.": "INR",
    "chf": "CHF", "fr.": "CHF", "pln": "PLN", "zł": "PLN", "zl": "PLN", "czk": "CZK", "kč": "CZK",
    "sek": "SEK", "nok": "NOK", "dkk": "DKK",
    "uah": "UAH", "₴": "UAH", "грн": "UAH", "грн.": "UAH", "гривень": "UAH", "гривні": "UAH",
    "rub": "RUB", "₽": "RUB", "руб": "RUB", "руб.": "RUB", "рублей": "RUB", "рубля": "RUB",
}
SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹", "UAH": "₴", "RUB": "₽", "PLN": "zł ", "CHF": "CHF ",
           "CZK": "Kč ", "SEK": "kr ", "NOK": "kr ", "DKK": "kr "}
_MULT_WORDS = {"k": 1e3, "thousand": 1e3, "tsd": 1e3, "tsd.": 1e3, "тыс": 1e3, "тыс.": 1e3, "тис": 1e3, "тис.": 1e3,
               "m": 1e6, "mm": 1e6, "million": 1e6, "millionen": 1e6, "mio": 1e6, "mio.": 1e6, "mln": 1e6,
               "млн": 1e6, "млн.": 1e6}
_CUR_ALT = "|".join(re.escape(c) for c in sorted(_CURRENCIES, key=len, reverse=True))
_MULT_ALT = "|".join(re.escape(c) for c in sorted(_MULT_WORDS, key=len, reverse=True))
_MONEY = re.compile(
    rf"(?:(?P<cur>{_CUR_ALT})\s*(?P<num>{_NUM})(?:\s*(?P<mult>{_MULT_ALT}))?{_LETTER_AFTER})"
    rf"|(?:(?P<num2>{_NUM})(?:\s*(?P<mult2>{_MULT_ALT}))?\s*(?P<cur2>{_CUR_ALT}){_LETTER_AFTER})",
    re.IGNORECASE,
)


def parse_money_cur(text: str | None, decimal: str | None = None) -> list[tuple[float, str]]:
    """All currency amounts in a string as (value, ISO code). Needs a currency marker so bare numbers are never
    money."""
    if not text:
        return []
    out = []
    for m in _MONEY.finditer(unicodedata.normalize("NFKC", text)):
        num = m.group("num") or m.group("num2")
        mult = (m.group("mult") or m.group("mult2") or "").lower()
        cur = _CURRENCIES[(m.group("cur") or m.group("cur2")).lower()]
        try:
            out.append((to_float(num, decimal, money=True) * _MULT_WORDS.get(mult, 1), cur))
        except ValueError:
            continue
    return out


def parse_money_all(text: str | None, decimal: str | None = None) -> list[float]:
    """All currency amounts in a string (any supported currency)."""
    return [v for v, _ in parse_money_cur(text, decimal)]


def parse_money(text: str | None, decimal: str | None = None) -> float | None:
    vals = parse_money_all(text, decimal)
    return vals[0] if vals else None


def money_currency(text: str | None) -> str | None:
    found = parse_money_cur(text)
    return found[0][1] if found else None


def money_in_text(amount: float, text: str | None, tol: float = 0.5, decimal: str | None = None) -> bool:
    return any(abs(v - amount) <= tol for v in parse_money_all(text, decimal))


# ---------------------------------------------------------------------------------------------------- lead times
_RANGE_SEP = r"(?:-|to|bis|à|a|al|do|tot|до|по|—)"
_WEEK_ALT = "|".join(re.escape(w) for w in _WEEK_WORDS)
_WEEKS = re.compile(
    rf"(?P<a>\d+(?:[.,]\d+)?)\s*(?:{_RANGE_SEP})\s*(?P<b>\d+(?:[.,]\d+)?)\s*(?P<u>{_WEEK_ALT})\.?{_LETTER_AFTER}"
    rf"|(?P<c>\d+(?:[.,]\d+)?)\s*(?P<u2>{_WEEK_ALT})\.?{_LETTER_AFTER}",
    re.IGNORECASE,
)


def parse_week_range(text: str | None) -> tuple[float, float] | None:
    """'38-42 weeks' -> (38, 42); '30 weeks' -> (30, 30); '44–48 Wochen' / '10-12 недель' / '6 mois' in weeks."""
    if not text:
        return None
    m = _WEEKS.search(_prep(text))
    if not m:
        return None
    mult = _UNITS[(m.group("u") or m.group("u2")).lower()][1]
    f = lambda s: float(s.replace(",", "."))  # noqa: E731 - lead times are small numbers; a comma is a decimal
    if m.group("a"):
        return round(f(m.group("a")) * mult, 2), round(f(m.group("b")) * mult, 2)
    v = round(f(m.group("c")) * mult, 2)
    return v, v


# ---------------------------------------------------------------------------------------------------- compare
@dataclass
class Comparison:
    ok: bool | None  # None = could not compare deterministically
    detail: str


def compare(required: str | None, operator: str, submitted: str | None, rel_tol: float = 0.005,
            decimal_required: str | None = None, decimal_submitted: str | None = None) -> Comparison:
    """Compare a submitted value against a requirement using normalised units."""
    if operator not in {">=", "<=", "=="}:
        return Comparison(None, f"operator '{operator}' is not numeric")
    rq = parse_quantity(required or "", decimal_required)
    sq = parse_quantity(submitted or "", decimal_submitted)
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

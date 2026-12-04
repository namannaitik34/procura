"""Documents in German, Russian, Ukrainian, French and others: numbers, units, prices, dates, encodings, and
results given both in the documents' language and in English."""

import pytest

from procura import api
from procura.ingest import decode_text, load_document
from procura.schemas import ScopeItem
from procura.specialists import bid_leveling
from procura.specialists.lead_time import categorize, clock_basis
from procura.tables import load_table, parse_date
from procura.units import compare, guess_decimal, parse_money_cur, parse_quantity, parse_week_range
from tests.conftest import FakeLLM


# ---------------------------------------------------------------------------------------------------- numbers
@pytest.mark.parametrize("text,decimal,value,dim", [
    ("65 kA", None, 65000, "current"),
    ("65,000 A", None, 65000, "current"),          # English thousands
    ("65.000 A", ",", 65000, "current"),           # German thousands
    ("65 000 A", ",", 65000, "current"),           # French / Russian thousands
    ("63,5 kA", ",", 63500, "current"),            # decimal comma
    ("1.250,5 kVA", None, 1250500, "apparent_power"),
    ("400 В", None, 400, "voltage"),               # Cyrillic volt
    ("65 кА", None, 65000, "current"),
    ("1 600 кВ·А", ",", 1_600_000, "apparent_power"),
    ("2 000 кВт", ",", 2_000_000, "power"),
    ("50 Гц", None, 50, "frequency"),
    ("40 °С", None, 40, "temperature_c"),          # Cyrillic С
    ("75 дБА", None, 75, "sound_dba"),
])
def test_numbers_and_units(text, decimal, value, dim):
    q = parse_quantity(text, decimal)
    assert q is not None and q.dimension == dim and q.value == pytest.approx(value)


def test_cyrillic_words_are_not_units():
    assert parse_quantity("установлен в 2 в ряд") is None   # lower-case "в" means "in", not volt


@pytest.mark.parametrize("text,weeks", [
    ("44-48 weeks from approved drawings", (44, 48)),
    ("40–44 Wochen ab Freigabe", (40, 44)),
    ("16-20 недель с даты заказа", (16, 20)),
    ("12 тижнів після затвердження", (12, 12)),
    ("14 à 16 semaines après commande", (14, 16)),
    ("6 meses", (26.09, 26.09)),
])
def test_lead_times(text, weeks):
    assert parse_week_range(text) == pytest.approx(weeks, abs=0.01)


def test_durations_compare_across_units():
    assert compare("5 Jahre", ">=", "24 Monate").ok is False
    assert compare("не менее 24 месяцев", ">=", "3 года").ok is True


@pytest.mark.parametrize("text,value,cur", [
    ("€ 18.000", 18000, "EUR"), ("1.284.500,00 EUR", 1284500, "EUR"), ("18 000 €", 18000, "EUR"),
    ("₹ 12,50,000", 1250000, "INR"), ("Rs. 5,00,000", 500000, "INR"), ("250 тыс. грн", 250000, "UAH"),
    ("1,2 млн руб.", 1200000, "RUB"), ("$1,184,500", 1184500, "USD"), ("CHF 12'500.-", 12500, "CHF"),
    ("12 500 zł", 12500, "PLN"),
])
def test_prices(text, value, cur):
    assert parse_money_cur(text, guess_decimal(text)) == [(pytest.approx(value), cur)]


def test_guess_decimal():
    assert guess_decimal("Toleranz 0,5 mm und Länge 12,25 m") == ","
    assert guess_decimal("tolerance 0.5 mm and length 12.25 m") == "."
    assert guess_decimal("Номинальный ток 4000 А") == ","
    assert guess_decimal("Rated current 4000 A") is None


# ---------------------------------------------------------------------------------------------------- files
def test_old_windows_encodings(tmp_path):
    ru = "=== PAGE 1 ===\nНоминальный ток: 4000 А\nТок короткого замыкания: 65 кА\n"
    (tmp_path / "ru.txt").write_bytes(ru.encode("cp1251"))
    assert "65 кА" in load_document(tmp_path / "ru.txt").pages[0]
    de = "Schaltanlage für Außenaufstellung, Größe 2.000 mm"
    assert decode_text(de.encode("cp1252")) == de
    assert decode_text(de.encode("utf-16")) == de


def test_semicolon_csv_european_dates_and_lead_time(tmp_path):
    (tmp_path / "log.csv").write_text(
        "tag;description;vendor;po_date;po_status;submittal_status;submittal_date;quoted_lead_time;promised_ship_date\n"
        "HV-1;Niederspannungs-Hauptverteilung 4000 A;Muster AG;15.01.2027;placed;approved;20.12.2026;"
        "40–44 Wochen nach Freigabe der Zeichnungen;\n", encoding="utf-8")
    row = load_table(tmp_path / "log.csv")[0]
    assert row.date("po_date").isoformat() == "2027-01-15"
    assert parse_week_range(row.get("quoted_lead_time")) == (40, 44)
    assert clock_basis(row.get("quoted_lead_time")) == "approval"
    assert categorize(row.get("description")) == "switchboard"
    assert clock_basis("16-20 недель с даты заказа") == "order"
    assert categorize("Дизель-генератор 2000 кВт") == "generator"
    assert parse_date("2026-12-15").isoformat() == "2026-12-15"


# ---------------------------------------------------------------------------------------------------- compliance
SPEC_DE = """=== PAGE 1 ===
# Abschnitt 26 24 13 - Niederspannungs-Schaltanlagen
Die Schaltanlage ist für die Innenaufstellung und mit Kupferschienen auszuführen. Der Hersteller liefert eine
vollständige Dokumentation.
2.2.A Bemessungsstrom der Sammelschiene: 4000 A.
2.2.C Bemessungskurzschlussstrom: mindestens 65 kA symmetrisch bei 400 V.
"""
SUB_DE = """=== PAGE 1 ===
# Technisches Datenblatt Beispiel GmbH
Die Schaltanlage wird mit Kupferschienen und für die Innenaufstellung geliefert. Der Prüfbericht ist beigefügt.
Nennstrom Sammelschiene: 4.000 A
Kurzschlussfestigkeit: 50 kA bei 400 V
"""
EXTRACTION_DE = {"language": "de", "requirements": [
    {"section": "2.2.A", "page": 1, "quote": "Bemessungsstrom der Sammelschiene: 4000 A.", "attribute": "busbar rated current",
     "operator": ">=", "value": "4000 A", "critical": True, "attribute_local": "Bemessungsstrom der Sammelschiene",
     "text_en": "Busbar rated current: 4000 A."},
    {"section": "2.2.C", "page": 1, "quote": "Bemessungskurzschlussstrom: mindestens 65 kA symmetrisch bei 400 V.",
     "attribute": "short-circuit rating", "operator": ">=", "value": "65 kA", "critical": True,
     "attribute_local": "Bemessungskurzschlussstrom", "text_en": "Rated short-circuit current: at least 65 kA at 400 V."},
]}
EVAL_DE = {"evaluations": [
    {"req_id": "R-2.2.A-1", "status": "complies", "submitted_value": "4.000 A", "evidence_doc_id": "sub_de",
     "evidence_page": 1, "evidence_quote": "Nennstrom Sammelschiene: 4.000 A", "explanation": "4,000 A meets 4000 A.",
     "explanation_local": "4.000 A erfüllt die geforderten 4000 A."},
    {"req_id": "R-2.2.C-1", "status": "deviates", "submitted_value": "50 kA", "evidence_doc_id": "sub_de",
     "evidence_page": 1, "evidence_quote": "Kurzschlussfestigkeit: 50 kA bei 400 V", "explanation": "50 kA < 65 kA.",
     "explanation_local": "50 kA liegt unter den geforderten 65 kA."},
]}


def test_german_documents_bilingual_results(tmp_path):
    (tmp_path / "spec_de.md").write_text(SPEC_DE, encoding="utf-8")
    (tmp_path / "sub_de.md").write_text(SUB_DE, encoding="utf-8")
    llm = FakeLLM({"extract_requirements": EXTRACTION_DE, "evaluate_": EVAL_DE})
    env = api.run_compliance(str(tmp_path / "spec_de.md"), [str(tmp_path / "sub_de.md")], "beispiel", llm=llm)
    res = env["result"]
    assert res["language"] == "de"
    a, c = res["findings"]
    # "4.000 A" in a German document is four thousand amperes: the numeric check passes instead of a false alarm
    assert a["status"] == "complies" and a["evidence_level"] in ("exact", "normalized")
    assert c["status"] == "deviates" and "R-2.2.C-1" in res["critical_deviations"]
    # both languages kept: original quotes (the proof), English translation, explanations in both
    assert a["requirement"]["text"].startswith("Bemessungsstrom") and a["requirement"]["text_en"].startswith("Busbar")
    assert a["requirement"]["attribute_local"] == "Bemessungsstrom der Sammelschiene"
    assert c["explanation_local"].startswith("50 kA liegt") and c["explanation"].startswith("50 kA < 65 kA")
    assert c["evidence"][0]["verified"]


def test_english_documents_stay_english_only(data_dir):
    from tests.test_compliance import EXTRACTION, _ev
    llm = FakeLLM({"extract_requirements": EXTRACTION, "evaluate_": {"evaluations": [
        _ev("R-2.2.C-1", "deviates", "50 kA", "vendor_b_calder", 2, "Short circuit rating: 50 kA symmetrical at 480 V")]}})
    env = api.run_compliance(str(data_dir / "spec" / "262413_switchboards.md"),
                             [str(data_dir / "submittals" / "vendor_b_calder.md")], "vendor_b_calder", llm=llm)
    assert env["result"]["language"] is None


# ---------------------------------------------------------------------------------------------------- bid leveling
BID_A = """=== PAGE 1 ===
# Angebot Schaltanlage HV-1 (Muster AG)
Gesamtsumme netto: 1.184.500,00 €
Schaltanlage HV-1, 4.000 A | 1.145.500,00 €
Fracht frei Baustelle | 39.000,00 €
Lieferzeit: 38-42 Wochen nach Freigabe der Zeichnungen.
"""
BID_B = """=== PAGE 1 ===
# Angebot Schaltanlage HV-1 (Beispiel GmbH)
Gesamtsumme netto: 1.050.000,00 €
Schaltanlage HV-1 | 1.050.000,00 €
Fracht: nicht enthalten.
Lieferzeit: 30-34 Wochen ab Auftrag.
"""
NONE = {"page": None, "quote": None, "text": None}


def _read(name, base_q, base_amt, lines, s2, lead):
    return {"vendor_name": name, "base_total": {"page": 1, "quote": base_q, "amount_text": base_amt},
            "line_items": [{"page": 1, "quote": q, "amount_text": amt, "description": d, "scope_ids": ids}
                           for q, amt, d, ids in lines],
            "scope": [{"scope_id": "S1", "status": "included", "page": 1, "quote": lines[0][0], "note": "."}, s2],
            "alternates": [], "exclusions": [], "lead_time": {"page": 1, "quote": lead, "text": lead},
            "validity_days": None, "validity": NONE, "escalation_clause": NONE, "payment_terms": NONE, "warranty": NONE}


READ_A = _read("Muster AG", "Gesamtsumme netto: 1.184.500,00 €", "1.184.500,00 €",
               [("Schaltanlage HV-1, 4.000 A | 1.145.500,00 €", "1.145.500,00 €", "Switchboard", ["S1"]),
                ("Fracht frei Baustelle | 39.000,00 €", "39.000,00 €", "Freight", ["S2"])],
               {"scope_id": "S2", "status": "included", "page": 1, "quote": "Fracht frei Baustelle | 39.000,00 €", "note": "."},
               "Lieferzeit: 38-42 Wochen nach Freigabe der Zeichnungen.")
READ_B = _read("Beispiel GmbH", "Gesamtsumme netto: 1.050.000,00 €", "1.050.000,00 €",
               [("Schaltanlage HV-1 | 1.050.000,00 €", "1.050.000,00 €", "Switchboard", ["S1"])],
               {"scope_id": "S2", "status": "excluded", "page": 1, "quote": "Fracht: nicht enthalten.", "note": "."},
               "Lieferzeit: 30-34 Wochen ab Auftrag.")
CHECKLIST = [ScopeItem(scope_id="S1", description="Schaltanlage"), ScopeItem(scope_id="S2", description="Fracht",
                                                                             allowance_usd=20000)]


def _docs(tmp_path, b_text=BID_B):
    (tmp_path / "bid_a.md").write_text(BID_A, encoding="utf-8")
    (tmp_path / "bid_b.md").write_text(b_text, encoding="utf-8")
    return [("a", load_document(tmp_path / "bid_a.md")), ("b", load_document(tmp_path / "bid_b.md"))]


def test_euro_bids_in_german_number_format(tmp_path):
    llm = FakeLLM({"read_bid_a": READ_A, "read_bid_b": READ_B})
    env = bid_leveling.level_bids(_docs(tmp_path), CHECKLIST, llm)
    res = env.result
    assert res["currency"] == "EUR"
    v = {x["vendor_id"]: x for x in res["vendors"]}
    assert v["a"]["base_bid_usd"] == 1184500 and v["b"]["base_bid_usd"] == 1050000
    # missing freight priced from the other bidder's €39,000, not invented
    assert v["b"]["adjusted_total_usd"] == 1089000
    assert res["recommended_vendor_id"] == "b" and any("€1,089,000" in r for r in res["award_reasons"])
    assert v["b"]["lead_time_weeks"] == [30, 34]


def test_mixed_currencies_are_never_converted(tmp_path):
    b = BID_B.replace("1.050.000,00 €", "$1,050,000.00")
    read_b = {**READ_B, "base_total": {"page": 1, "quote": "Gesamtsumme netto: $1,050,000.00", "amount_text": "$1,050,000.00"},
              "line_items": [{"page": 1, "quote": "Schaltanlage HV-1 | $1,050,000.00", "amount_text": "$1,050,000.00",
                              "description": "Switchboard", "scope_ids": ["S1"]}]}
    llm = FakeLLM({"read_bid_a": READ_A, "read_bid_b": read_b})
    env = bid_leveling.level_bids(_docs(tmp_path, b), CHECKLIST, llm)
    assert env.result["currency"] == "MIXED"
    assert "different currencies (EUR, USD)" in env.result["award_reasons"][0] and env.needs_human

"""Regressions from the first held-out (Project Beta) run, 2026-11-29.

1. Dot-leader price lists: the model quoted only the label ("Startup and commissioning") and stopped at the
   dots, so the amount on the same line was never inside the quote and every Harrowgate price was rejected.
2. "75 dBA at 7 m": the unit parser read the distance (7 m) instead of the sound level.
"""

from pathlib import Path

import pytest

from procura.ingest import load_document
from procura.specialists.bid_leveling import _Money, _verified_amount
from procura.units import compare, parse_quantity

BETA = Path(__file__).resolve().parents[1] / "data" / "project_beta"


@pytest.fixture
def harrowgate():
    d = load_document(BETA / "bids" / "bid_vendor_d_harrowgate.md")
    return d, {d.doc_id: d}


@pytest.mark.parametrize("label,amount", [
    ("TOTAL, ITEMS 1-6", "$1,412,000"),
    ("Startup and commissioning", "$18,000"),
    ("HG-2000D generator set, enclosure, 26 hr sub-base tank", "$1,286,500"),
])
def test_label_only_quote_finds_amount_on_same_line(harrowgate, label, amount):
    doc, docs = harrowgate
    amt, src = _verified_amount(doc, _Money(page=1, quote=label, amount_text=amount), docs)
    assert amt is not None and src.verified
    assert amount in src.quote  # citation widened to the full line so a person sees the amount


def test_label_quote_with_wrong_amount_still_rejected(harrowgate):
    doc, docs = harrowgate
    amt, _ = _verified_amount(doc, _Money(page=1, quote="Startup and commissioning", amount_text="$81,000"), docs)
    assert amt is None  # the amount must really be on that line


def test_invented_label_still_rejected(harrowgate):
    doc, docs = harrowgate
    amt, src = _verified_amount(doc, _Money(page=1, quote="Commissioning services", amount_text="$18,000"), docs)
    assert amt is None and not src.verified


def test_dba_compares_sound_level_not_distance():
    q = parse_quantity("75 dBA at 7 m (23 ft)")
    assert q.dimension == "sound_dba" and q.value == 75
    assert compare("75 dBA at 7 m", "<=", "78 dBA at 7 m (23 ft)").ok is False
    assert compare("75 dBA at 7 m", "<=", "72 dBA at 7 m").ok is True
    assert parse_quantity("85 dB(A) at 1 m").value == 85

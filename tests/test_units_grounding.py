import pytest

from procura.grounding import verify_quote
from procura.ingest import load_document
from procura.units import compare, parse_quantity


@pytest.mark.parametrize(
    "text,value,dim",
    [
        ("65 kA", 65000, "current"),
        ("65,000 A RMS symmetrical", 65000, "current"),
        ("65kAIC", 65000, "current"),
        ("100 kA symmetrical at 480 V", 100000, "current"),
        ("480Y/277 VAC", 480, "voltage"),
        ("90 inches", 90 * 25.4, "length"),
        ("92 in (including lifting eyes)", 92 * 25.4, "length"),
        ("2500 kVA", 2.5e6, "apparent_power"),
        ("52 weeks", 52, "time_weeks"),
    ],
)
def test_parse_quantity(text, value, dim):
    q = parse_quantity(text)
    assert q is not None and q.dimension == dim and q.value == pytest.approx(value)


def test_compare_normalised_units():
    assert compare("65 kA", ">=", "65,000 A").ok is True
    assert compare("65 kA", ">=", "50 kA").ok is False
    assert compare("90 inches", "<=", "92 in").ok is False
    assert compare("90 inches", "<=", "2286 mm").ok is True
    assert compare("65 kA", ">=", "480 V").ok is None  # unit mismatch -> no guess
    assert compare("copper", "text", "aluminum").ok is None


def test_ingest_pages(data_dir):
    spec = load_document(data_dir / "spec" / "262413_switchboards.md")
    assert spec.page_count == 3
    assert "SWITCHBOARDS" in spec.title
    assert "2.2 RATINGS" in spec.page_text(2)


def test_verify_quote(data_dir):
    sub = load_document(data_dir / "submittals" / "vendor_a_northbridge.md")
    # markdown table cell text, whitespace-insensitive
    assert verify_quote(sub, "Short-circuit current rating | 100 kA symmetrical at 480 V", 2).found
    # elided quote, fragments must be in order
    assert verify_quote(sub, "Main device: 4000 A ... LSIG electronic trip.", 2).found
    # wrong page cited -> found and corrected
    r = verify_quote(sub, "Certificate NB-SC-2291 attached to this submittal", 1)
    assert r.found and r.page == 4
    # invented text -> rejected
    assert not verify_quote(sub, "Short-circuit current rating: 200 kA", None).found
    assert not verify_quote(sub, "ok", None).found  # too short to verify

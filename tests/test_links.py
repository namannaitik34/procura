"""Documents from links: fetched safely, then checked exactly like uploads. No real network is used."""

import socket

import pytest
from starlette.testclient import TestClient

import procura.ui.links as links
from procura.ui.server import ROOT, build_app
from procura.ui.uploads import UploadError

PROJECT = ROOT / "demo" / "project_alpha.json"
SPEC_MD = (ROOT / "data" / "project_beta" / "spec" / "263213_engine_generators.md").read_bytes()
ARTICLE = b"""<!doctype html><html><head><title>Kestrel KG-1750 data sheet</title>
<script>var tracking = "do not keep me";</script><style>.x{}</style></head>
<body><nav>Home | Products</nav><article><h1>Kestrel KG-1750</h1>
<p>Standby rating: 1,750 kWe at 0.8 power factor.</p><p>Sound level: 78 dBA at 7 m.</p>
<table><tr><td>Fuel tank</td><td>18 hours</td></tr></table></article><footer>(c) Kestrel</footer></body></html>"""


@pytest.fixture
def public_dns(monkeypatch):
    """Every host name resolves to a public address unless the test says otherwise."""
    table = {}

    def fake(host, port, *a, **k):
        ip = table.get(host, "93.184.216.34")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]
    monkeypatch.setattr(links.socket, "getaddrinfo", fake)
    return table


@pytest.fixture
def web(monkeypatch, public_dns):
    """Fake internet: url -> (status, headers, body)."""
    pages = {}
    seen = []

    def get(url):
        seen.append(url)
        return pages.get(url, (404, {}, b""))
    monkeypatch.setattr(links, "_http_get", get)
    return pages, seen


# ---------- safety ----------
@pytest.mark.parametrize("url,why", [
    ("http://example.com/spec.pdf", "https"),
    ("file:///etc/passwd", "https"),
    ("https://user:pw@example.com/x.pdf", "password"),
    ("https://example.com:8443/x.pdf", "port"),
    ("https://127.0.0.1/x.pdf", "private"),
    ("https://10.1.2.3/x.pdf", "private"),
    ("https://169.254.169.254/latest/meta-data", "private"),
    ("https://[::1]/x.pdf", "private"),
])
def test_unsafe_links_refused(url, why):
    with pytest.raises(UploadError, match=why):
        links.check_url(url, "Spec")


def test_nat64_addresses_judged_by_the_ipv4_inside():
    assert links._is_public("64:ff9b::9765:32a")        # 151.101.3.42, a public CDN address
    assert not links._is_public("64:ff9b::a00:1")       # 10.0.0.1 wrapped: still private
    assert not links._is_public("64:ff9b::a9fe:a9fe")   # 169.254.169.254 (cloud metadata) wrapped


def test_hostname_resolving_to_private_address_refused(public_dns):
    public_dns["intranet.example.com"] = "192.168.1.20"
    with pytest.raises(UploadError, match="private"):
        links.check_url("https://intranet.example.com/spec.pdf", "Spec")


def test_redirect_to_private_address_refused(web):
    pages, seen = web
    pages["https://example.com/spec"] = (302, {"location": "https://169.254.169.254/secret"}, b"")
    with pytest.raises(UploadError, match="private"):
        links.fetch_link("https://example.com/spec", "Spec")
    assert seen == ["https://example.com/spec"]  # the private address was never requested


def test_login_wall_and_size_limit(web, monkeypatch):
    pages, _ = web
    pages["https://example.com/locked.pdf"] = (403, {}, b"")
    with pytest.raises(UploadError, match="login"):
        links.fetch_link("https://example.com/locked.pdf", "Spec")
    monkeypatch.setattr(links, "MAX_BYTES", 10)
    pages["https://example.com/big.pdf"] = (200, {"content-type": "application/pdf"}, b"%PDF-" + b"x" * 20)
    with pytest.raises(UploadError, match="MB"):
        links.fetch_link("https://example.com/big.pdf", "Spec")


# ---------- content ----------
def test_web_page_becomes_paged_text(web):
    pages, _ = web
    pages["https://example.com/kestrel"] = (200, {"content-type": "text/html; charset=utf-8"}, ARTICLE)
    data, name = links.fetch_link("https://example.com/kestrel", "Submittal")
    text = data.decode()
    assert name == "kestrel.md"
    assert "=== PAGE 1 ===" in text and "1,750 kWe" in text and "78 dBA at 7 m" in text and "18 hours" in text
    assert "tracking" not in text and "Home | Products" not in text and "(c) Kestrel" not in text


def test_pdf_detected_by_content(web):
    pages, _ = web
    pages["https://example.com/download?id=7"] = (200, {"content-type": "application/octet-stream"}, b"%PDF-1.7 ...")
    _, name = links.fetch_link("https://example.com/download?id=7", "Spec")
    assert name.endswith(".pdf")


def test_share_links_become_direct_downloads():
    assert links.direct_download("https://drive.google.com/file/d/AbC_123-x/view?usp=sharing") == \
        "https://drive.google.com/uc?export=download&id=AbC_123-x"
    assert links.direct_download("https://www.dropbox.com/s/k3y/spec.pdf?dl=0").endswith("dl=1")
    assert links.direct_download("https://example.com/a.pdf") == "https://example.com/a.pdf"


def test_share_link_that_returns_a_page_is_refused(web):
    pages, _ = web
    pages["https://www.dropbox.com/s/gone/spec.pdf?dl=1"] = (200, {"content-type": "text/html"},
                                                            b"<html><title>Dropbox - Error</title><p>Not found</p></html>")
    with pytest.raises(UploadError, match="web page instead of the file"):
        links.fetch_link("https://www.dropbox.com/s/gone/spec.pdf?dl=0", "Spec")


def test_unknown_content_refused(web):
    pages, _ = web
    pages["https://example.com/pic"] = (200, {"content-type": "image/png"}, b"\x89PNG....")
    with pytest.raises(UploadError, match="image/png"):
        links.fetch_link("https://example.com/pic", "Spec")


# ---------- end to end through the app ----------
def test_project_and_seller_from_links(web, tmp_path):
    pages, _ = web
    pages["https://example.com/specs/263213.md"] = (200, {"content-type": "text/markdown"}, SPEC_MD)
    pages["https://example.com/kestrel"] = (200, {"content-type": "text/html"}, ARTICLE)
    c = TestClient(build_app(PROJECT, uploads_root=tmp_path, access_code=""))
    s = c.post("/api/upload/project", data={"name": "From links",
                                            "spec_url": "https://example.com/specs/263213.md"}).json()
    assert s["source"] == "upload", s
    s = c.post("/api/upload/vendor", data={"name": "Kestrel", "submittal_url": "https://example.com/kestrel"}).json()
    assert [v["vendor_id"] for v in s["project"]["vendors"]] == ["kestrel"]
    d = c.get("/api/doc", params={"id": "kestrel_sub"}).json()
    assert d["source_url"] == "https://example.com/kestrel" and any("78 dBA" in p for p in d["pages"])
    assert c.get("/api/doc", params={"id": "spec"}).json()["source_url"] == "https://example.com/specs/263213.md"


def test_bad_link_gives_a_clear_error(web, tmp_path):
    c = TestClient(build_app(PROJECT, uploads_root=tmp_path, access_code=""))
    r = c.post("/api/upload/project", data={"name": "X", "spec_url": "https://10.0.0.1/spec.pdf"})
    assert r.status_code == 400 and "private" in r.json()["error"]
    r = c.post("/api/upload/project", data={"name": "X"})
    assert r.status_code == 400 and "paste a link" in r.json()["error"]


def test_links_still_need_the_access_code(web, tmp_path):
    pages, seen = web
    c = TestClient(build_app(PROJECT, uploads_root=tmp_path, access_code="secret-code"))
    r = c.post("/api/upload/project", data={"name": "X", "spec_url": "https://example.com/specs/263213.md"})
    assert r.status_code == 403 and not seen  # nothing is downloaded for a locked visitor

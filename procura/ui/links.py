"""Bring a document in from a link instead of a file: a PDF, a plain-text or CSV file, or a web page (article).

The server downloads the link and hands back (bytes, file name), so the result goes through exactly the same checks
as an upload (allowed type, size, readable text). Because the site can be public, fetching is fenced in:

* https only, standard port, no user:password in the link;
* every host the link (or a redirect) points to must resolve to a public internet address: private, loopback,
  link-local, cloud-metadata and other reserved ranges are refused, so the server can't be used to reach inside a
  network;
* redirects are followed by hand (at most 5), each one checked again;
* the download stops at the upload size limit and after a timeout.

Public "anyone with the link" Google Drive and Dropbox share links are turned into direct-download links.
"""

from __future__ import annotations

import html
import ipaddress
import re
import socket
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit

from .uploads import MAX_BYTES, UploadError

TIMEOUT_S = 20
MAX_REDIRECTS = 5
PAGE_CHARS = 3500          # web pages are split into pseudo-pages so citations still point somewhere useful
USER_AGENT = "ProcuraDocumentFetcher/1.0"


# ---------------------------------------------------------------------------------------------------- safety
_NAT64 = ipaddress.ip_network("64:ff9b::/96")  # IPv6-only networks wrap IPv4 addresses in this prefix


def _is_public(ip: str) -> bool:
    a = ipaddress.ip_address(ip)
    if isinstance(a, ipaddress.IPv6Address):
        if a.ipv4_mapped:
            a = a.ipv4_mapped
        elif a in _NAT64:  # judge the IPv4 address inside, so a wrapped private address is still refused
            a = ipaddress.IPv4Address(int(a) & 0xFFFFFFFF)
    return a.is_global and not (a.is_multicast or a.is_reserved or a.is_loopback or a.is_link_local or a.is_private)


def check_url(url: str, label: str) -> str:
    """Return the link if it is safe to fetch, else raise UploadError with a reason a person can act on."""
    url = url.strip()
    if len(url) > 2000:
        raise UploadError(f"{label}: that link is too long.")
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise UploadError(f"{label}: only https:// links can be fetched.")
    if parts.username or parts.password:
        raise UploadError(f"{label}: links with a user name or password in them are not accepted.")
    if parts.port not in (None, 443):
        raise UploadError(f"{label}: links to unusual ports are not accepted.")
    host = parts.hostname
    if not host:
        raise UploadError(f"{label}: that does not look like a web link.")
    try:  # a raw IP address in the link is judged as written, without asking DNS
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if not _is_public(str(literal)):
            raise UploadError(f"{label}: that link points to a private or internal address, which is not allowed.")
        return url
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise UploadError(f"{label}: could not find the site '{host}'.") from e
    addrs = {i[4][0] for i in infos}
    if not addrs or not all(_is_public(a) for a in addrs):
        raise UploadError(f"{label}: that link points to a private or internal address, which is not allowed.")
    return url


def direct_download(url: str) -> str:
    """Public Google Drive / Dropbox share pages -> their direct-download form. Other links unchanged."""
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    if host == "drive.google.com":
        m = re.match(r"^/file/d/([A-Za-z0-9_-]+)", p.path)
        file_id = m.group(1) if m else (parse_qs(p.query).get("id") or [None])[0]
        if file_id:
            return f"https://drive.google.com/uc?export=download&id={file_id}"
    if host in ("www.dropbox.com", "dropbox.com"):
        q = {k: v[-1] for k, v in parse_qs(p.query).items()}
        q["dl"] = "1"
        return urlunsplit((p.scheme, p.netloc, p.path, urlencode(q), ""))
    return url


# ---------------------------------------------------------------------------------------------------- fetching
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401 - urllib hook
        return None  # surface 3xx to us, so every hop is checked


_OPENER = urllib.request.build_opener(_NoRedirect)


def _http_get(url: str) -> tuple[int, dict[str, str], bytes]:
    """One GET, no redirects followed. Returns (status, lower-case headers, body). Body capped at MAX_BYTES + 1."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        resp = _OPENER.open(req, timeout=TIMEOUT_S)
    except urllib.error.HTTPError as e:  # 3xx (redirect) and 4xx/5xx arrive here
        return e.code, {k.lower(): v for k, v in e.headers.items()}, b""
    with resp:
        headers = {k.lower(): v for k, v in resp.headers.items()}
        body = resp.read(MAX_BYTES + 1)
        return resp.status, headers, body


def _download(url: str, label: str) -> tuple[str, dict[str, str], bytes]:
    for _ in range(MAX_REDIRECTS + 1):
        check_url(url, label)
        try:
            status, headers, body = _http_get(url)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise UploadError(f"{label}: could not download the link ({getattr(e, 'reason', e)}).") from e
        if status in (301, 302, 303, 307, 308) and headers.get("location"):
            url = urljoin(url, headers["location"])
            continue
        if status in (401, 403):
            raise UploadError(f"{label}: the site refused the download (HTTP {status}). Links that need a login "
                              "don't work; share it as 'anyone with the link', or download and upload the file.")
        if status != 200:
            raise UploadError(f"{label}: the link returned HTTP {status}.")
        if len(body) > MAX_BYTES:
            raise UploadError(f"{label}: the linked file is over {MAX_BYTES // (1024 * 1024)} MB.")
        if not body:
            raise UploadError(f"{label}: the link returned an empty file.")
        return url, headers, body
    raise UploadError(f"{label}: too many redirects.")


# ---------------------------------------------------------------------------------------------------- web pages
class _TextOf(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "button", "iframe", "template"}
    BLOCK = {"p", "div", "section", "article", "main", "li", "ul", "ol", "table", "tr", "br", "h1", "h2", "h3",
             "h4", "h5", "h6", "blockquote", "pre", "dd", "dt", "figcaption"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self.BLOCK:
            self.out.append("\n")
        if tag in ("td", "th"):
            self.out.append(" | ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.skip:
            self.out.append(data)


def html_to_text(raw: bytes, charset: str | None) -> tuple[str, str]:
    """(title, text) of a web page, with page markers every ~PAGE_CHARS so citations have page numbers."""
    p = _TextOf()
    p.feed(raw.decode(charset or "utf-8", errors="replace"))
    lines = [re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in "".join(p.out).split("\n")]
    paras, cur = [], []
    for ln in lines:
        if ln:
            cur.append(ln)
        elif cur:
            paras.append(" ".join(cur)); cur = []
    if cur:
        paras.append(" ".join(cur))
    pages, page = [], ""
    for para in paras:
        if page and len(page) + len(para) > PAGE_CHARS:
            pages.append(page); page = ""
        page += para + "\n\n"
    if page:
        pages.append(page)
    title = html.unescape(p.title).strip()
    body = "\n".join(f"=== PAGE {i} ===\n{pg.strip()}\n" for i, pg in enumerate(pages, 1))
    return title, (f"# {title}\n\n" if title else "") + body


# ---------------------------------------------------------------------------------------------------- entry point
def fetch_link(url: str, label: str) -> tuple[bytes, str]:
    """Download a link and return (bytes, file name with the right extension) for the normal upload checks."""
    shared = direct_download(url.strip())
    is_share_link = shared != url.strip()
    final_url, headers, body = _download(shared, label)
    ctype = headers.get("content-type", "").split(";")[0].strip().lower()
    charset = (re.search(r"charset=([\w-]+)", headers.get("content-type", "")) or [None, None])[1]
    stem = PurePosixPath(urlsplit(final_url).path).stem or "linked"
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", stem)[:40] or "linked"
    disp = re.search(r'filename\*?="?([^";]+)"?', headers.get("content-disposition", ""))
    name_hint = disp.group(1) if disp else urlsplit(final_url).path

    if body[:5] == b"%PDF-" or ctype == "application/pdf":
        if body[:5] != b"%PDF-":
            raise UploadError(f"{label}: the link said PDF but did not return one.")
        return body, f"{stem}.pdf"
    if ctype in ("text/html", "application/xhtml+xml") or body.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html")):
        if is_share_link:  # a Drive/Dropbox link should give the file itself; a page means error, login or deleted
            raise UploadError(f"{label}: the share link returned a web page instead of the file. Check it is shared "
                              "as 'anyone with the link' and still exists, or download and upload it.")
        title, text = html_to_text(body, charset)
        return text.encode("utf-8"), f"{stem}.md"
    ext = PurePosixPath(name_hint.lower()).suffix
    if ctype == "text/csv" or ext == ".csv":
        return body, f"{stem}.csv"
    if ctype == "application/json" or ext == ".json":
        return body, f"{stem}.json"
    if ctype.startswith("text/") or ext in (".txt", ".md"):
        return body, f"{stem}{ext if ext in ('.md', '.txt') else '.txt'}"
    raise UploadError(f"{label}: the link returned '{ctype or 'unknown'}' content. Link to a PDF, a text or CSV "
                      "file, or a web page.")

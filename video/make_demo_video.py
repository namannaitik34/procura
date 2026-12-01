"""Record the Procura demo video: a scripted walkthrough of the real UI with on-screen captions.

    pip install playwright imageio-ffmpeg        # uses your installed Chrome; no browser download
    python video/make_demo_video.py              # -> video/out/procura_demo.mp4 (1920x1080, silent)

It starts a local Procura server (recorded run, no API key needed, nothing billed), drives Chrome like a person
would, and records the screen. Captions are drawn on the page, so they are part of the video. Add your own voice
afterwards (e.g. Clipchamp: import the MP4, record narration, export).
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import imageio_ffmpeg
from playwright.sync_api import Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "video" / "out"
BETA = ROOT / "data" / "project_beta"
W, H = 1920, 1080
LIVE_URL = "https://procura-17wy.onrender.com"
REPO_URL = "https://github.com/namannaitik34/procura"

# Fake cursor + caption bar, injected into every page so they show up in the recording.
OVERLAY_JS = """
(() => {
  const css = `
    #__cur{position:fixed;left:0;top:0;width:26px;height:26px;margin:-13px 0 0 -13px;border-radius:50%;
      border:3px solid #f2a93b;background:rgba(242,169,59,.18);z-index:2147483647;pointer-events:none;
      transition:transform .12s ease, opacity .2s;box-shadow:0 2px 10px rgba(0,0,0,.35);opacity:0}
    #__cur.down{transform:scale(.7);background:rgba(242,169,59,.55)}
    #__cap{position:fixed;left:50%;bottom:44px;transform:translateX(-50%) translateY(12px);z-index:2147483646;
      max-width:1280px;padding:18px 28px 18px 26px;border-radius:16px;background:rgba(11,20,30,.97);color:#f4f1ea;
      backdrop-filter:blur(8px);
      font:500 28px/1.35 Inter,'Segoe UI',system-ui,sans-serif;letter-spacing:-.01em;border-left:6px solid #f2a93b;
      box-shadow:0 20px 50px -10px rgba(0,0,0,.6);opacity:0;transition:opacity .35s ease, transform .35s ease;pointer-events:none}
    #__cap.on{opacity:1;transform:translateX(-50%) translateY(0)}
    #__cap small{display:block;font:700 15px/1 Inter,'Segoe UI',sans-serif;letter-spacing:.12em;text-transform:uppercase;
      color:#f2a93b;margin-bottom:9px}
    #__cap b{color:#ffcf7a;font-weight:700}
    .toast{display:none !important}`;
  const boot = () => {
    if (document.getElementById('__cur')) return;
    const st = document.createElement('style'); st.textContent = css; document.head.appendChild(st);
    const cur = document.createElement('div'); cur.id = '__cur'; document.body.appendChild(cur);
    const cap = document.createElement('div'); cap.id = '__cap'; document.body.appendChild(cap);
    addEventListener('mousemove', e => { cur.style.opacity = 1; cur.style.left = e.clientX + 'px'; cur.style.top = e.clientY + 'px'; }, true);
    addEventListener('mousedown', () => cur.classList.add('down'), true);
    addEventListener('mouseup', () => cur.classList.remove('down'), true);
    window.__caption = (kicker, html) => {
      if (!html) { cap.classList.remove('on'); return; }
      cap.classList.remove('on');
      setTimeout(() => { cap.innerHTML = (kicker ? `<small>${kicker}</small>` : '') + html; cap.classList.add('on'); }, 180);
    };
  };
  if (document.readyState === 'loading') addEventListener('DOMContentLoaded', boot); else boot();
})();
"""

CARD = """<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap">
<style>
  html,body{margin:0;height:100%;background:radial-gradient(900px 500px at 75% 20%,rgba(242,169,59,.20),transparent 70%),
    linear-gradient(180deg,#16273a,#0b141e);color:#f4f1ea;font-family:Inter,'Segoe UI',sans-serif}
  .w{height:100%;display:flex;flex-direction:column;justify-content:center;padding:0 170px;box-sizing:border-box}
  .logo{width:84px;height:84px;border-radius:24px;display:grid;place-items:center;font-size:36px;color:#1a1206;
    background:linear-gradient(135deg,#ffcf7a,#f2a93b 55%,#d98a1c);box-shadow:0 14px 40px -10px rgba(242,169,59,.8);margin-bottom:40px}
  .k{font-size:22px;font-weight:700;letter-spacing:.14em;text-transform:uppercase;color:#f2a93b;margin-bottom:22px}
  h1{font-size:96px;line-height:1.02;letter-spacing:-.045em;margin:0 0 26px;font-weight:800}
  h1 em{font-style:normal;background:linear-gradient(90deg,#d98a1c,#f2a93b);-webkit-background-clip:text;color:transparent}
  p{font-size:34px;line-height:1.45;color:#c3ced9;margin:0;max-width:1400px}
  .stats{display:grid;grid-template-columns:repeat(4,1fr);gap:28px;margin-top:56px}
  .st{background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.1);border-radius:22px;padding:30px}
  .st b{display:block;font-size:76px;font-weight:800;letter-spacing:-.04em;line-height:1;margin-bottom:16px;color:#fff}
  .st span{font-size:24px;color:#b9c5d1;line-height:1.4}
  .links{margin-top:54px;display:flex;flex-direction:column;gap:18px;font-size:34px}
  .links span{color:#f2a93b;font-weight:700;display:inline-block;width:150px}
</style></head><body><div class="w">{{BODY}}</div></body></html>"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(port: int) -> subprocess.Popen:
    env = {**os.environ, "ANTHROPIC_API_KEY": "video-only-no-calls", "PYTHONIOENCODING": "utf-8"}
    env.pop("PROCURA_ACCESS_CODE", None)
    env.pop("ANTHROPIC_BASE_URL", None)
    p = subprocess.Popen([sys.executable, "-m", "procura.ui", "--port", str(port)], cwd=ROOT, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            return p
        except OSError:
            time.sleep(0.25)
    p.kill()
    raise RuntimeError("Procura server did not start")


class Shot:
    def __init__(self, page: Page):
        self.page = page

    def wait(self, s: float):
        self.page.wait_for_timeout(int(s * 1000))

    def cap(self, kicker: str, html: str, hold: float = 0.0):
        self.page.evaluate("([k, h]) => window.__caption && window.__caption(k, h)", [kicker, html])
        if hold:
            self.wait(hold)

    def move(self, selector: str, steps: int = 28):
        box = self.page.locator(selector).first.bounding_box()
        assert box, f"not visible: {selector}"
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        self.page.mouse.move(x, y, steps=steps)
        return x, y

    def click(self, selector: str, pause: float = 0.35):
        self.page.locator(selector).first.scroll_into_view_if_needed()
        x, y = self.move(selector)
        self.wait(pause)
        self.page.mouse.click(x, y)

    def scroll_to(self, selector: str, offset: int = 120, settle: float = 1.2):
        self.page.evaluate("([s, o]) => { const e = document.querySelector(s); "
                           "window.scrollTo({top: e.getBoundingClientRect().top + scrollY - o, behavior: 'smooth'}); }",
                           [selector, offset])
        self.wait(settle)

    def top(self):
        self.page.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})")
        self.wait(0.8)

    def card(self, inner: str, hold: float):
        self.page.set_content(CARD.replace("{{BODY}}", inner), wait_until="networkidle")
        self.page.evaluate("document.fonts.ready")
        self.wait(hold)


def record(base: str) -> Path:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        ctx = browser.new_context(viewport={"width": W, "height": H}, device_scale_factor=1,
                                  record_video_dir=str(OUT / "raw"), record_video_size={"width": W, "height": H},
                                  color_scheme="dark")
        ctx.add_init_script(OVERLAY_JS)
        page = ctx.new_page()
        s = Shot(page)

        # ---------- 1. title ----------
        s.card('<div class="logo">◆</div><div class="k">Kaya Amber hackathon · Track 03 · Vertical Agents</div>'
               '<h1>Procura<br><em>Prove every number.</em></h1>'
               '<p>Procurement specialists for construction that read the documents, check their own work, '
               'and hand off to a person when they are not sure.</p>', 6.5)

        # ---------- 2. home page ----------
        page.goto(base + "/", wait_until="networkidle")
        page.evaluate("document.fonts.ready")
        s.wait(0.6)
        s.cap("The product", "Four specialists that an AI agent like <b>Amber</b> calls over MCP: spec compliance, "
              "bid leveling, lead time and delivery risk.", 6.5)
        s.move(".hero-visual .mk-check")
        s.cap("Every answer is proven", "Each finding quotes the <b>exact page</b> it read. Code then checks the quote "
              "exists and re-checks the number: 50 kA vs 65 kA fails.", 6.5)
        s.scroll_to("#how", 40)
        s.cap("How it works", "Upload the spec and the bids → Claude reads and quotes → <b>code verifies</b> → "
              "a person decides.", 5.5)
        s.scroll_to("#why", 40)
        s.cap("Why it stands out", "The model never grades itself. Confidence comes from the evidence, and weak "
              "evidence goes to a person.", 5.5)
        s.scroll_to("#compare", 40)
        s.cap("Honest comparison", "Procore, Kaya, DESTINI and Datagrid are mature tools for single steps. "
              "Procura makes the <b>whole chain verifiable</b>.", 7)
        # load the recorded run into this browser's session before switching pages, so no empty screen is filmed
        page.evaluate("fetch('/api/replay', {method: 'POST'}).then(r => r.ok)")
        s.cap("", "")

        # ---------- 3. the app: recorded real run ----------
        page.goto(base + "/app", wait_until="networkidle")
        page.wait_for_selector(".vcard")
        s.wait(0.8)
        s.cap("Demo · switchboard package", "A real Claude Opus 5.5 run on three sellers. Each submittal is checked "
              "line by line against the spec.", 6)
        s.click('[data-finding="vendor_b_calder|R-2.2.C-1"]')
        page.wait_for_selector("#drawer.open")
        s.cap("Evidence, not opinion", "Calder offers <b>50 kA</b>; the spec needs <b>65 kA</b>. Both quotes are "
              "verified in the documents, and the numeric check fails.", 7)
        s.click('#drawerBody button.src[data-src*="vendor_b_calder"]')
        page.wait_for_selector("#drawerBody mark")
        s.wait(0.6)
        s.cap("Click any source", "The document opens at the cited page with the quote highlighted.", 5.5)
        s.click("#drawerClose")
        s.wait(0.5)
        s.click('[data-finding="vendor_c_westmark|R-2.2.C-1"]')
        page.wait_for_selector("#drawer.open")
        s.cap("Units handled by code", "Westmark writes “65,000 A”. Code converts it to 65 kA, so it "
              "<b>complies</b>, even though the words differ.", 6)
        s.click("#drawerClose")
        s.wait(0.4)
        s.click('[data-filter="critical"]')
        s.cap("Focus on what matters", "Filter to critical deviations: rating, listing, fit and seismic.", 5)

        # ---------- 4. bid leveling ----------
        s.click('[data-tab="leveling"]')
        page.wait_for_selector(".headline")
        s.wait(0.5)
        s.cap("Bid leveling", "Westmark is recommended at <b>$1,074,000</b>, with every reason listed and a person "
              "signing off.", 6)
        s.scroll_to("#dumbbell", 200)
        s.cap("The cheapest bid isn’t", "Calder bid <b>$962,000</b>, but its missing scope levels it to "
              "<b>$1,100,400</b>, and its 50 kA rating makes it ineligible.", 7)
        s.scroll_to(".vlev", 90)
        s.cap("Every adjustment cited", "Missing freight is priced from what the other bidders charged, never "
              "invented. Westmark’s own lines add up to $10,000 more than its total.", 7)
        s.top()

        # ---------- 5. delivery risk ----------
        s.click('[data-tab="risk"]')
        page.wait_for_selector("#ranges svg")
        s.wait(0.5)
        s.cap("Delivery risk · no LLM", "4,000 simulations per item, from vendor quotes and past slips. "
              "Same inputs, same answer, $0.", 6)
        page.evaluate("""() => { const c = [...document.querySelectorAll('.rcard')]
            .find(r => r.querySelector('.tag')?.textContent.trim() === 'MSB-1'); c.id = 'msb1'; }""")
        s.scroll_to("#msb1 .actions", 330)
        s.cap("The fix, priced", "The switchboard is <b>94%</b> likely to be late. Fast-tracking the submittal: "
              "<b>10%, for $0</b>. Switching vendor: 48% for +$110,500.", 8)
        s.top()

        # ---------- 6. audit trail ----------
        s.click('[data-tab="trail"]')
        page.wait_for_selector(".trail-row")
        s.cap("Built for agents", "Every call returns the same JSON Amber receives over MCP: sources, confidence, "
              "hand-off reasons, tokens and cost.", 6)
        s.click(".trail-row details summary")
        s.wait(2.5)

        # ---------- 7. your own documents ----------
        s.top()
        s.click('[data-tab="upload"]')
        page.wait_for_selector("#fProject")
        s.cap("Your own documents", "The engineer uploads the spec and scope checklist. Here: a generator project "
              "the prompts never saw.", 4)
        page.locator('#fProject input[name="name"]').click()
        page.keyboard.type("Data Hall 3 - Generator", delay=45)
        page.locator('#fProject input[name="package"]').click()
        page.keyboard.type("Generator G-1, spec 26 32 13", delay=35)
        page.set_input_files('#fProject input[name="spec"]', str(BETA / "spec" / "263213_engine_generators.md"))
        page.set_input_files('#fProject input[name="checklist"]', str(BETA / "bids" / "scope_checklist.json"))
        s.wait(0.6)
        s.click('#fProject button[type="submit"]')
        page.wait_for_selector("#fVendor input[name='submittal']")
        s.wait(0.8)
        s.cap("Each seller adds their documents", "Every file is opened on upload, so an unreadable scan is "
              "refused before any paid run.", 3)
        page.locator('#fVendor input[name="name"]').click()
        page.keyboard.type("Kestrel Generator Systems", delay=40)
        page.set_input_files('#fVendor input[name="submittal"]', str(BETA / "submittals" / "vendor_e_kestrel.md"))
        page.set_input_files('#fVendor input[name="bid"]', str(BETA / "bids" / "bid_vendor_e_kestrel.md"))
        s.wait(0.5)
        s.click('#fVendor button[type="submit"]')
        page.wait_for_selector(".up-sellers li")
        s.wait(0.6)
        s.top()
        s.move("#btnLive")
        s.cap("One click to run", "<b>Run live with Claude</b>: about 3 minutes and $0.62 for three sellers. "
              "On this held-out project: <b>100% accuracy, 0 false approvals</b>.", 7)
        s.cap("", "")

        # ---------- 8. results + links ----------
        s.card('<div class="k">Measured, not claimed</div><h1>Tested on documents<br>the prompts never saw</h1>'
               '<div class="stats">'
               '<div class="st"><b>100%</b><span>compliance accuracy on the held-out project (54/54)</span></div>'
               '<div class="st"><b>0</b><span>false approvals: no real problem marked “complies”</span></div>'
               '<div class="st"><b>14/14</b><span>full-chain checks (12/14 on the first run, reported too)</span></div>'
               '<div class="st"><b>$0.66</b><span>per full run with Claude Opus 5.5, about 3 minutes</span></div>'
               '</div>', 8)
        s.card('<div class="logo">◆</div><h1>Procura</h1>'
               '<p>Verified procurement specialists your agent can call.</p>'
               f'<div class="links"><div><span>Live</span>{LIVE_URL.removeprefix("https://")}</div>'
               f'<div><span>Code</span>{REPO_URL.removeprefix("https://")}</div></div>', 7)

        video = page.video
        ctx.close()
        browser.close()
        return Path(video.path())


def to_mp4(webm: Path, mp4: Path) -> None:
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(webm), "-c:v", "libx264", "-preset", "medium",
                    "-crf", "18", "-pix_fmt", "yuv420p", "-r", "30", "-movflags", "+faststart", "-an", str(mp4)],
                   check=True)


def main() -> None:
    shutil.rmtree(OUT / "raw", ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)
    before = {p.name for p in (ROOT / "uploads").glob("*")} if (ROOT / "uploads").exists() else set()
    port = free_port()
    server = start_server(port)
    try:
        webm = record(f"http://127.0.0.1:{port}")
    finally:
        server.terminate()
        # remove only the project this recording uploaded
        for p in (ROOT / "uploads").glob("*") if (ROOT / "uploads").exists() else []:
            if p.name not in before:
                shutil.rmtree(p, ignore_errors=True)
    mp4 = OUT / "procura_demo.mp4"
    to_mp4(webm, mp4)
    shutil.rmtree(OUT / "raw", ignore_errors=True)
    print(f"Video: {mp4}")


if __name__ == "__main__":
    main()

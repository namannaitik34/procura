"""Download the real public documents listed in data/real/sources.json and check each SHA-256.

    python eval/fetch_real_docs.py

The PDFs are not stored in this repository; their owners keep their rights. Each goes into its own folder under
data/real/raw/. A file whose hash differs (the owner changed it) is reported and kept aside, never used silently.
"""

from __future__ import annotations

import hashlib
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "data" / "real" / "sources.json"
RAW = ROOT / "data" / "real" / "raw"


def main() -> int:
    docs = json.loads(SOURCES.read_text(encoding="utf-8"))["documents"]
    bad = 0
    for key, d in docs.items():
        dest = RAW / d["file"]
        if dest.exists() and hashlib.sha256(dest.read_bytes()).hexdigest() == d["sha256"]:
            print(f"ok      {key}")
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(d["url"], headers={"User-Agent": "Mozilla/5.0 (procura-eval)"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                data = r.read()
        except Exception as e:  # noqa: BLE001
            print(f"FAILED  {key}: {e}")
            bad += 1
            continue
        got = hashlib.sha256(data).hexdigest()
        if got != d["sha256"]:
            dest.with_suffix(".changed.pdf").write_bytes(data)
            print(f"CHANGED {key}: the owner's file differs from the one scored (sha256 {got[:16]}); saved aside")
            bad += 1
            continue
        dest.write_bytes(data)
        print(f"fetched {key} ({len(data):,} bytes)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

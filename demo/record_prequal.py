"""Record the vendor pre-qualification step of a demo project with the real model (run via record_prequal.ps1).

One model call per seller. Writes <snapshot dir>/prequal_<vendor_id>.json, which "Load recorded run" then shows.
Usage: python demo/record_prequal.py [alpha|beta|path/to/project.json]   (default: alpha)
"""

import json
import sys
from pathlib import Path

from procura import api

ROOT = Path(__file__).resolve().parents[1]
arg = sys.argv[1] if len(sys.argv) > 1 else "alpha"
path = Path(arg) if arg.endswith(".json") else ROOT / "demo" / f"project_{arg}.json"
project = json.loads((path if path.is_absolute() else ROOT / path).read_text(encoding="utf-8"))
snap = ROOT / project["snapshot"]["dir"]
leveling = json.loads((snap / "leveling.json").read_text(encoding="utf-8"))
total = 0.0
for v in project["vendors"]:
    out = api.run_prequalification([str(ROOT / v["prequal"])], v["vendor_id"], v["name"], None, project["as_of"],
                                   project.get("prequal_required_through"), leveling)
    (snap / f"prequal_{v['vendor_id']}.json").write_text(json.dumps(out, indent=2, ensure_ascii=False),
                                                        encoding="utf-8")
    r = out["result"]
    total += out["meta"]["cost_usd"]
    print(f"{v['name']}: {r.get('decision', r.get('error'))}  (${out['meta']['cost_usd']:.3f}, {out['meta']['latency_s']} s)")
print(f"Saved to {snap}. Total ${total:.2f}.")

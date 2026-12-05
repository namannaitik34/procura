"""Record the two discovery specialists on the demo project with the real model (run via record_discovery.ps1).

Searches the sample library (data/library), not the web, so the recorded run is repeatable and costs no searches.
Product discovery: 1 query call + up to 5 identify calls + 3 compliance checks. Vendor discovery: 1 query call +
1 reading call. Writes demo/snapshot/products.json and suppliers.json, which "Load recorded run" then shows.
"""

import json
from pathlib import Path

from procura import api
from procura.web import LIBRARY_DIR

ROOT = Path(__file__).resolve().parents[1]
project = json.loads((ROOT / "demo" / "project_alpha.json").read_text(encoding="utf-8"))
snap = ROOT / project["snapshot"]["dir"]
d = project["discovery"]
reqs = json.loads((snap / "requirements.json").read_text(encoding="utf-8"))["result"]["requirements"]

prod = api.run_product_discovery(str(ROOT / project["spec"]), d["item"], d["unavailable"], d["exclude_makers"], reqs,
                                 3, str(LIBRARY_DIR), project["package"])
(snap / "products.json").write_text(json.dumps(prod, indent=2, ensure_ascii=False), encoding="utf-8")
r = prod["result"]
for c in r.get("candidates", []):
    n = c["counts"]
    print(f"  {c['rank']}. {c['manufacturer']} {c['product']}: {c['verdict']} ({n['meets']}/{n['of']} met, "
          f"{n['falls_short']} short, {n['to_check']} to check, {n['not_shown']} not shown)")
print(f"Equivalent products: ${prod['meta']['cost_usd']:.3f}, {prod['meta']['latency_s']} s, "
      f"{prod['meta']['llm_calls']} calls{'  ERROR ' + r['error'] if 'error' in r else ''}")

sup = api.run_vendor_discovery(d["trade"], d["region"], d["must_have"], d["exclude_vendors"], library=str(LIBRARY_DIR))
(snap / "suppliers.json").write_text(json.dumps(sup, indent=2, ensure_ascii=False), encoding="utf-8")
r = sup["result"]
for v in r.get("vendors", []):
    print(f"  {v['rank']}. {v['name']}: {v['status']} ({v['sources_count']} page(s)) {'; '.join(v['gaps'])}")
print(f"New suppliers: ${sup['meta']['cost_usd']:.3f}, {sup['meta']['latency_s']} s, {sup['meta']['llm_calls']} calls, "
      f"{len(r.get('dropped', []))} dropped{'  ERROR ' + r['error'] if 'error' in r else ''}")
print(f"Saved to {snap}. Total ${prod['meta']['cost_usd'] + sup['meta']['cost_usd']:.2f}.")

/* Procura demo UI - vanilla JS, no build step. Renders the specialists' Envelopes. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (v) => v == null ? "–" : "$" + Math.round(v).toLocaleString("en-US");
const kmoney = (v) => "$" + (v / 1000).toLocaleString("en-US", { maximumFractionDigits: 0 }) + "k";
const pct = (v) => v == null ? "–" : Math.round(v * 100) + "%";
const fmtDate = (iso) => iso ? new Date(iso + "T00:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }) : "–";

let S = null;            // server state
let tab = "compliance";
let filter = "all";
let busy = false;
let drawerStack = [];

/* ---------- status vocab: every status = icon + label + status color ---------- */
const STATUS = {
  complies: ["good", "✓", "Complies"],
  deviates: ["critical", "✕", "Deviates"],
  missing: ["serious", "–", "Missing"],
  needs_review: ["warning", "?", "Needs review"],
  eligible: ["good", "✓", "Eligible"],
  conditional: ["warning", "!", "Conditional"],
  ineligible: ["critical", "✕", "Ineligible"],
  high: ["critical", "▲", "High"],
  medium: ["warning", "●", "Medium"],
  low: ["good", "▼", "Low"],
  unlinked: ["neutral", "⛓", "Unlinked"],
  approve: ["good", "✓", "Approve"],
  approve_as_noted: ["good", "✓", "Approve as noted"],
  revise_and_resubmit: ["critical", "↺", "Revise & resubmit"],
  reject: ["critical", "✕", "Reject"],
  included: ["good", "✓", "Included"],
  excluded: ["critical", "✕", "Excluded"],
  by_others: ["serious", "→", "By others"],
  not_addressed: ["serious", "–", "Not addressed"],
  clarified: ["warning", "!", "Clarified"],
};
const SEV_RISK = { high: "critical", medium: "serious", low: "neutral" };
const CSS = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

function pill(key, extra = "", asButton = "") {
  const [tone, ic, label] = STATUS[key] || ["neutral", "•", key];
  const tag = asButton ? "button" : "span";
  return `<${tag} class="pill s-${tone}" ${asButton}><span class="dot"></span><span class="ic" aria-hidden="true">${ic}</span>${esc(label)}${extra}</${tag}>`;
}
function riskPill(sev) {
  const tone = SEV_RISK[sev] || "neutral";
  return `<span class="pill s-${tone}"><span class="dot"></span>${esc(sev)}</span>`;
}
function srcChip(s) {
  if (!s || !s.doc_id) return "";
  const where = s.page ? `p.${s.page}` : s.row ? `row ${s.row}` : "";
  const cls = s.verified === false ? "src unverified" : "src";
  const title = s.verified === false ? "Quote NOT found in the document: not trusted" : "Verified against the document. Click to open.";
  return `<button class="${cls}" title="${esc(title)}" data-src='${esc(JSON.stringify(s))}'>${esc(s.doc_id)} ${esc(where)}${s.verified === false ? " ✕" : ""}</button>`;
}
const vendorName = (vid) => (S.project.vendors.find((v) => v.vendor_id === vid) || {}).name || vid;

/* ---------- API ---------- */
async function call(method, url, body) {
  const r = await fetch(url, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
function toast(msg) {
  document.querySelectorAll(".toast").forEach((old) => old.remove());
  const t = document.createElement("div");
  t.className = "toast"; t.textContent = msg; document.body.appendChild(t);
  setTimeout(() => t.remove(), 6000);
}

/* ---------- header ---------- */
function renderHeader() {
  const p = S.project;
  const n = p.vendors.length;
  $("#project").innerHTML = `<div class="p-name">${esc(p.name)}${S.source === "upload" ? ' <span class="own">your documents</span>' : ""}</div><div class="p-pkg">${esc(p.package)} · ${n} seller${n === 1 ? "" : "s"} · as of ${fmtDate(p.as_of)}</div>`;
  const chip = $("#modeChip");
  chip.className = "mode-chip" + (S.mode === "live" ? " live" : "");
  chip.textContent = S.mode === "replay" ? S.project.snapshot.label : S.mode === "live" ? `Live · ${S.model}` : "No run loaded";
  $("#btnLive").disabled = busy || !S.has_key || (!S.can.compliance && !S.locked);
  $("#btnLive").title = !S.has_key ? "No API key in the UI server. Start it with run_ui.ps1 to enter one." :
    S.locked ? "Needs the access code (Documents tab)." :
    !S.can.compliance ? "Add at least one seller's submittal first (Documents tab)." :
    "Run every specialist now with Claude";
  $("#btnReplay").disabled = busy || !S.can.replay;
  $("#btnReplay").title = S.can.replay ? "" : "Only the demo project has a recorded run.";
}

/* ---------- documents (uploads) ---------- */
const baseName = (rel) => (rel || "").split("/").pop();
function fileField(name, label, accept, help, required) {
  // A file OR a link: the server downloads the link and runs the same checks as an upload.
  return `<div class="field"><span class="flabel">${esc(label)}${required ? ' <i class="req">required</i>' : ' <i class="opt">optional</i>'}</span>
    <input type="file" name="${name}" accept="${accept}" aria-label="${esc(label)} file">
    <div class="or-link"><span>or</span><input type="url" name="${name}_url" inputmode="url" pattern="https://.*"
      placeholder="paste a link: https://…/document.pdf or a web page" aria-label="${esc(label)} link"></div>
    ${help ? `<span class="fhelp">${help}</span>` : ""}</div>`;
}
function renderUpload() {
  const p = S.project, own = S.source === "upload";
  const docRow = (label, rel) => rel ? `<li><span class="meta">${esc(label)}</span> ${srcChip({ doc_id: baseName(rel).replace(/\.[^.]+$/, "") })}</li>` : "";
  const current = own ? `<div class="card up-current">
      <div><div class="label">Current project</div><b>${esc(p.name)}</b> <span class="meta">${esc(p.package)}</span></div>
      <ul class="up-files">${docRow("Spec", p.spec)}${docRow("Scope checklist", p.checklist)}${docRow("Schedule", p.schedule)}${docRow("Procurement log", p.procurement_log)}</ul>
      <button class="btn" data-act="demo">Back to the demo project</button></div>`
    : `<div class="card up-current"><div><div class="label">Now showing</div><b>${esc(p.name)}</b> <span class="meta">the built-in demo. Its documents are fixed.</span></div>
      <span class="meta">Start your own project below; the demo stays one click away.</span></div>`;

  const sellers = own ? (p.vendors.length ? `<ul class="up-sellers">${p.vendors.map((v) => `<li>
      <div><b>${esc(v.name)}</b><div class="up-files-inline">${srcChip({ doc_id: baseName(v.submittal).replace(/\.[^.]+$/, "") })}${v.bid ? srcChip({ doc_id: baseName(v.bid).replace(/\.[^.]+$/, "") }) : '<span class="meta">no bid uploaded</span>'}
      ${S.compliance[v.vendor_id] ? pill(S.compliance[v.vendor_id].result.recommendation) : ""}</div></div>
      <button class="btn small" data-remove="${esc(v.vendor_id)}" ${busy ? "disabled" : ""}>Remove</button></li>`).join("")}</ul>`
    : `<p class="meta">No sellers yet.</p>`) : "";

  const next = !own ? "" : !p.vendors.length ? "Add at least one seller, then run the check."
    : !S.has_key ? "Ready. To run it, restart the UI with run_ui.ps1 and enter an API key."
    : `Ready. Press <b>Run live with Claude</b> (top right). About ${p.vendors.length + 1 + (S.can.leveling ? p.vendors.filter((v) => v.bid).length : 0)} model calls, roughly $${(0.15 * p.vendors.length + (S.can.leveling ? 0.07 * p.vendors.filter((v) => v.bid).length : 0) + 0.02).toFixed(2)}.`;

  if (S.locked) {
    return `<p class="lede">Check your own documents. The engineer uploads the spec, each seller uploads what they are offering.</p>
      ${current}
      <form class="card up-card up-lock" id="fUnlock">
        <div class="up-who"><span class="who-ic">🔒</span><div><h3>Access code needed</h3>
          <div class="meta">Uploads and live Claude runs use the team’s API key, so they are protected on this hosted demo.
          The recorded demo project is open to everyone.</div></div></div>
        <label class="field"><span class="flabel">Access code</span>
          <input name="code" type="password" required autocomplete="off" maxlength="200" placeholder="Code from the Procura team"></label>
        <div class="btns-row"><button class="btn primary" type="submit">Unlock</button>
          <a class="btn" href="/app#demo">Open the recorded demo instead</a></div>
      </form>`;
  }
  return `<p class="lede">Check your own documents. The engineer uploads the spec, each seller uploads what they are offering.
    Upload a file or paste a public <b>https</b> link (a PDF, a text file or a web page). PDF needs a text layer.</p>
    ${current}
    <div class="up-grid">
      <form class="card up-card" id="fProject">
        <div class="up-who"><span class="who-ic">1</span><div><h3>Engineer</h3><div class="meta">The rules every seller must meet${own ? ". Creating a new project replaces the current one." : ""}</div></div></div>
        <label class="field"><span class="flabel">Project name <i class="req">required</i></span><input name="name" required maxlength="120" placeholder="e.g. Data Hall 2"></label>
        <label class="field"><span class="flabel">Package <i class="opt">optional</i></span><input name="package" maxlength="160" placeholder="e.g. Switchboard MSB-2, spec 26 24 13"></label>
        ${fileField("spec", "Specification", ".pdf,.md,.txt", "The spec section the equipment must meet.", true)}
        ${fileField("checklist", "Scope checklist", ".csv,.txt,.json", "Needed to compare prices. One item per line (<code>Freight to site | 20000</code>), or a CSV with <code>description</code> and <code>allowance_usd</code> columns.", false)}
        <details class="up-more"><summary>Delivery risk files (optional)</summary>
          ${fileField("schedule", "Schedule", ".csv", "Columns include <code>equipment_tag</code>, <code>start</code>, <code>total_float_days</code>.", false)}
          ${fileField("procurement_log", "Procurement log", ".csv", "Columns include <code>tag</code>, <code>po_status</code>, <code>submittal_status</code>, <code>quoted_lead_time</code>.", false)}
          <label class="field"><span class="flabel">Equipment tag being bought <i class="opt">optional</i></span><input name="equipment_tag" maxlength="40" placeholder="e.g. MSB-2"></label>
        </details>
        <button class="btn primary" type="submit" ${busy ? "disabled" : ""}>${own ? "Start a new project" : "Create project"}</button>
      </form>
      <form class="card up-card ${own ? "" : "locked"}" id="fVendor">
        <div class="up-who"><span class="who-ic">2</span><div><h3>Sellers</h3><div class="meta">What each vendor is offering, and at what price</div></div></div>
        ${own ? `${sellers}
        <label class="field"><span class="flabel">Seller name <i class="req">required</i></span><input name="name" required maxlength="120" placeholder="e.g. Acme Switchgear"></label>
        ${fileField("submittal", "Submittal", ".pdf,.md,.txt", "Product data the seller sent for approval.", true)}
        ${fileField("bid", "Price quote / bid", ".pdf,.md,.txt", "Needed for bid leveling.", false)}
        <button class="btn primary" type="submit" ${busy || p.vendors.length >= 6 ? "disabled" : ""}>Add seller</button>`
        : `<p class="meta">Create a project first. Then each seller's submittal and bid go here (up to 6 sellers).</p>`}
      </form>
    </div>
    ${next ? `<div class="card up-next">${next}</div>` : ""}`;
}

async function unlock(form) {
  const btn = form.querySelector("button[type=submit]");
  btn.disabled = true;
  try {
    S = await call("POST", "/api/unlock", { code: form.code.value });
    toast("Unlocked. You can upload documents and run Claude live.");
  } catch (e) { toast(e.message); }
  btn.disabled = false; tab = "upload"; render();
}

async function submitForm(form) {
  const url = form.id === "fProject" ? "/api/upload/project" : "/api/upload/vendor";
  busy = true;
  const btn = form.querySelector("button[type=submit]");
  const label = btn.textContent;
  const hasLink = [...form.querySelectorAll("input[type=url]")].some((i) => i.value.trim());
  btn.disabled = true; btn.textContent = hasLink ? "Downloading and checking…" : "Uploading and checking…";
  try {
    const r = await fetch(url, { method: "POST", body: new FormData(form) });
    const j = await r.json().catch(() => ({ error: r.statusText }));
    if (!r.ok) throw new Error(j.error || r.statusText);
    S = j;
    toast(form.id === "fProject" ? "Project created. Now add the sellers." : "Seller added.");
  } catch (e) {
    toast(e.message);
    btn.textContent = label;
  }
  busy = false; tab = "upload"; render();
}

/* ---------- empty ---------- */
function renderUnavailable(what) {
  return `<div class="empty"><h1>${esc(what)}</h1><p>Add the missing documents in the Documents tab, then run again.</p>
    <div class="btns"><button class="btn" data-tab="upload">Go to Documents</button></div></div>`;
}
function renderEmpty() {
  if (S.source === "upload") {
    return `<div class="empty"><h1>${esc(S.project.name)}: ready to check</h1>
      <p>${S.project.vendors.length} seller(s) uploaded. Run the specialists to check each submittal against your spec${S.can.leveling ? ", level the bids" : ""}${S.can.risk ? " and test delivery risk" : ""}.</p>
      <div class="btns"><button class="btn" data-tab="upload">Documents</button>
      <button class="btn primary" data-act="live" ${S.has_key && S.can.compliance ? "" : "disabled"}>Run live with Claude</button></div></div>`;
  }
  return `<div class="empty">
    <h1>Award the switchboard package, with every number traced to a document</h1>
    <p>Three bids, three submittals, one schedule. Procura's specialists check each submittal against the spec,
    level the bids on a common scope, and test whether the award arrives in time. Click any finding to see the exact
    page it came from.</p>
    <div class="btns">
      <button class="btn" data-act="replay">Load recorded run</button>
      <button class="btn primary" data-act="live" ${S.has_key ? "" : "disabled"}>Run live with Claude</button>
      <button class="btn" data-tab="upload">Use your own documents</button>
    </div>
    <div class="flow"><span class="box">Spec + submittals</span>→<span class="box">① Compliance</span>→<span class="box">② Bid leveling</span>→<span class="box">③ Lead time + delivery risk</span>→<span class="box">Award decision for a person</span></div>
  </div>`;
}

/* ---------- 1. compliance ---------- */
function natKey(sec) { return sec.split(".").map((x) => (isNaN(x) ? x : x.padStart(3, "0"))).join("."); }

function renderCompliance() {
  const vids = S.project.vendors.map((v) => v.vendor_id).filter((v) => S.compliance[v]);
  if (!vids.length) return renderEmpty();
  const reqs = new Map();
  const cell = {};
  for (const vid of vids) {
    for (const f of S.compliance[vid].result.findings) {
      const r = f.requirement;
      if (!reqs.has(r.req_id)) reqs.set(r.req_id, r);
      cell[vid + "|" + r.req_id] = f;
    }
  }
  let rows = [...reqs.values()].sort((a, b) => natKey(a.req_id).localeCompare(natKey(b.req_id)));
  if (filter === "problems") rows = rows.filter((r) => vids.some((v) => (cell[v + "|" + r.req_id] || {}).status !== "complies"));
  if (filter === "critical") rows = rows.filter((r) => r.critical && vids.some((v) => ["deviates", "missing"].includes((cell[v + "|" + r.req_id] || {}).status)));

  const cards = vids.map((vid) => {
    const env = S.compliance[vid], res = env.result, sm = res.summary;
    const c = (k, label) => `<div class="count"><b class="tabnum">${sm[k] ?? 0}</b><span><i class="dot" style="background:var(--${STATUS[k][0]})"></i>${label}</span></div>`;
    return `<div class="card vcard">
      <h3>${esc(vendorName(vid))}</h3>
      <div class="sub">${res.submittal_doc_ids.map(esc).join(", ")}</div>
      ${pill(res.recommendation)}
      <div class="counts">${c("complies", "complies")}${c("deviates", "deviates")}${c("missing", "missing")}${c("needs_review", "review")}</div>
      <div class="conf">Confidence <span class="bar"><i style="width:${env.confidence * 100}%"></i></span> <b class="tabnum">${pct(env.confidence)}</b></div>
      <div class="meta" style="margin-top:6px">${res.critical_deviations.length} critical issue(s) · ${env.meta.llm_calls} model call(s) · $${env.meta.cost_usd.toFixed(2)} · ${Math.round(env.meta.latency_s)} s</div>
    </div>`;
  }).join("");

  const head = vids.map((v) => `<th>${esc(vendorName(v))}</th>`).join("");
  const body = rows.map((r) => {
    const cells = vids.map((vid) => {
      const f = cell[vid + "|" + r.req_id];
      if (!f) return `<td><span class="meta">–</span></td>`;
      return `<td>${pill(f.status, "", `data-finding="${esc(vid)}|${esc(r.req_id)}" title="Click for evidence"`)}</td>`;
    }).join("");
    return `<tr><td class="sec">${esc(r.section)}</td>
      <td class="req"><div class="req-attr">${esc(r.attribute)}${r.critical ? '<span class="crit" title="Safety, rating, code listing, fit or seismic">CRITICAL</span>' : ""}</div>
      <div class="req-text">${esc(r.text)}</div></td>${cells}</tr>`;
  }).join("");

  const chip = (k, label) => `<button class="chip ${filter === k ? "on" : ""}" data-filter="${k}">${label}</button>`;
  return `<p class="lede">Each submittal checked line by line against the spec (${esc(S.project.package)}). The model quotes the spec and the
    submittal; code verifies every quote exists in the document and re-checks numbers with unit conversion (65,000 A = 65 kA).
    Click any status for the evidence.</p>
    <div class="grid3">${cards}</div>
    <div class="filters">${chip("all", `All requirements (${reqs.size})`)}${chip("problems", "Any vendor has an issue")}${chip("critical", "Critical deviations")}</div>
    <div class="table-scroll"><table class="matrix"><thead><tr><th>¶</th><th>Requirement</th>${head}</tr></thead><tbody>${body || `<tr><td colspan="9" class="meta">Nothing matches this filter.</td></tr>`}</tbody></table></div>`;
}

function showFinding(vid, reqId) {
  const f = S.compliance[vid].result.findings.find((x) => x.requirement.req_id === reqId);
  const r = f.requirement;
  const LEVEL = {
    exact: "Verified quote; same value as the spec; numeric check passes.",
    normalized: "Verified quote; numeric check passes after unit conversion.",
    textual: "Verified quote; qualitative requirement judged by the model.",
    inferred: "No verifiable quote, or model and code disagree: not trusted.",
    none: "The submittal does not address this requirement.",
  };
  const ev = f.evidence.length ? f.evidence.map((s) => `
    <div class="quote"><div class="q">“${esc(s.quote)}”</div>
      <div class="where"><span>${s.verified ? '<span class="verified">✓ verified in document</span>' : '<span class="notverified">✕ not found in document</span>'} · ${esc(s.doc_id)} p.${esc(s.page)}</span>${srcChip(s)}</div></div>`).join("")
    : `<p class="meta">No evidence quoted: the submittal is silent on this.</p>`;
  openDrawer(`${r.section} · ${r.attribute}`, `
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">${pill(f.status)} <span class="meta">${esc(vendorName(vid))}</span>${r.critical ? '<span class="crit">CRITICAL</span>' : ""}</div>
    ${f.needs_human ? `<div class="human"><b>Needs a person.</b> Confidence ${pct(f.confidence)} is below the hand-off threshold, or a critical item could not be settled.</div>` : ""}
    <div class="field-label">Spec requires <span class="val">${esc(r.operator)} ${esc(r.value ?? "")}</span></div>
    <div class="quote"><div class="q">“${esc(r.text)}”</div><div class="where"><span><span class="verified">✓ verified</span> · ${esc(r.source.doc_id)} p.${esc(r.source.page)}</span>${srcChip(r.source)}</div></div>
    <div class="field-label">Submittal says ${f.submitted_value ? `<span class="val">${esc(f.submitted_value)}</span>` : ""}</div>${ev}
    <div class="field-label">Why</div><p>${esc(f.explanation)}</p>
    <div class="field-label">Confidence</div>
    <div class="conf"><span class="bar"><i style="width:${f.confidence * 100}%"></i></span><b class="tabnum">${pct(f.confidence)}</b></div>
    <p class="meta">Evidence level <b>${esc(f.evidence_level)}</b>: ${esc(LEVEL[f.evidence_level] || "")} Confidence is set by code from the evidence, never by the model.</p>`);
}

/* ---------- 2. leveling ---------- */
function renderLeveling() {
  if (!S.leveling) return renderEmpty();
  const L = S.leveling, R = L.result;
  const rec = R.vendors.find((v) => v.vendor_id === R.recommended_vendor_id);
  const head = rec ? `<div class="card headline">
      <div><div class="label">Recommended award</div><div class="big">${esc(rec.vendor_name)}</div></div>
      <div><div class="label">Leveled total</div><div class="big tabnum">${money(rec.adjusted_total_usd)}</div></div>
      <div>${pill(rec.award_eligibility)}</div>
      ${R.spread_usd != null ? `<div><div class="label">Next best</div><div class="tabnum">+${money(R.spread_usd)}</div></div>` : ""}
      <div style="flex-basis:100%"><ul class="reasons">${R.award_reasons.map((x) => `<li class="${x.length > 220 ? "clamp" : ""}" title="${x.length > 220 ? "Click to expand" : ""}">${esc(x)}</li>`).join("")}</ul></div>
    </div>` : `<div class="card">No technically acceptable bid.</div>`;

  const cards = R.vendors.map((v) => {
    const adj = v.adjustments.map((a) => `<li><div class="row1"><span>${esc(a.description)}</span><span class="amt">+${money(a.amount_usd)}</span></div>
      <div class="basis">${esc(a.basis)}</div><div class="srcs">${a.sources.map(srcChip).join("")}</div></li>`).join("") || `<li class="meta">No adjustments.</li>`;
    const risks = v.risks.map((r) => `<li><div class="row1"><span>${esc(r.description)}</span>${riskPill(r.severity)}</div>
      <div class="srcs">${(r.sources || []).map(srcChip).join("")}</div></li>`).join("") || `<li class="meta">None flagged.</li>`;
    const scope = v.lines.map((ln) => `<span class="sid">${esc(ln.scope_id)}</span><span title="${esc(ln.note || "")}">${esc(ln.description)}</span>${pill(ln.status)}`).join("");
    const gaps = v.unpriced_gaps.length ? `<div class="human"><b>Unpriced: a person must price these</b><ul>${v.unpriced_gaps.map((g) => `<li>${esc(g)}</li>`).join("")}</ul></div>` : "";
    return `<div class="card vlev">
      <div style="display:flex;justify-content:space-between;gap:8px;align-items:center"><h3>#${v.rank} ${esc(v.vendor_name)}</h3>${pill(v.award_eligibility)}</div>
      <div class="totals"><span class="from">${money(v.base_bid_usd)}</span>→<span class="to">${money(v.adjusted_total_usd)}</span></div>
      <div class="why ${(v.eligibility_reason || "").length > 160 ? "clamp" : ""}" title="Click to expand">${esc(v.eligibility_reason || "")}</div>
      <div class="meta">Lead time ${v.lead_time_weeks ? `${v.lead_time_weeks[0]}-${v.lead_time_weeks[1]} weeks` : "–"} · valid ${v.validity_days ?? "–"} days</div>
      ${gaps}
      <div class="sub-h">Adjustments to a common scope</div><ul class="items">${adj}</ul>
      <div class="sub-h">Commercial and technical risks</div><ul class="items">${risks}</ul>
      <div class="sub-h">Scope checklist</div><div class="scope">${scope}</div>
    </div>`;
  }).join("");

  return `<p class="lede">Bids rarely cover the same scope. Gaps are priced at the median of what the other bidders charged,
    then the estimator's allowance, else flagged unpriced. Never invented. Compliance results decide eligibility.</p>
    ${head}
    <div class="section-title">Base bid vs leveled total</div>
    <div class="card chart-card"><div class="legend">
      <span><i class="lg-dot lg-hollow"></i>Base bid as submitted</span>
      <span><i class="lg-dot" style="background:var(--good)"></i>Leveled · eligible</span>
      <span><i class="lg-dot" style="background:var(--warning)"></i>Leveled · conditional</span>
      <span><i class="lg-dot" style="background:var(--critical)"></i>Leveled · ineligible</span></div>
      <div id="dumbbell"></div></div>
    <div class="section-title">Where each leveled total comes from</div>
    <div class="grid3">${cards}</div>`;
}

function drawDumbbell() {
  const host = $("#dumbbell");
  if (!host || !S.leveling) return;
  const vs = S.leveling.result.vendors.filter((v) => v.base_bid_usd != null);
  const W = host.clientWidth || 900, rowH = 54, top = 14, left = 210, right = 150, H = top + vs.length * rowH + 30;
  const vals = vs.flatMap((v) => [v.base_bid_usd, v.adjusted_total_usd ?? v.base_bid_usd]);
  const step = 50000;
  const lo = Math.floor(Math.min(...vals) * 0.98 / step) * step, hi = Math.ceil(Math.max(...vals) * 1.02 / step) * step;
  const x = (v) => left + ((v - lo) / (hi - lo)) * (W - left - right);
  const surface = CSS("--surface"), muted = CSS("--muted"), axis = CSS("--axis");
  const tone = { eligible: CSS("--good"), conditional: CSS("--warning"), ineligible: CSS("--critical") };
  let g = "";
  for (let t = lo; t <= hi; t += step) {
    g += `<line class="grid" x1="${x(t)}" x2="${x(t)}" y1="${top - 4}" y2="${H - 26}"/>
      <text class="axis-label" x="${x(t)}" y="${H - 10}" text-anchor="middle">${kmoney(t)}</text>`;
  }
  vs.forEach((v, i) => {
    const y = top + i * rowH + rowH / 2, b = v.base_bid_usd, a = v.adjusted_total_usd ?? b;
    const [, ic, label] = STATUS[v.award_eligibility];
    g += `<text class="row-label" x="0" y="${y + 4}">${esc(v.vendor_name)}</text>
      <line x1="${x(b)}" x2="${x(a)}" y1="${y}" y2="${y}" stroke="${axis}" stroke-width="2"/>
      <circle cx="${x(b)}" cy="${y}" r="6" fill="${surface}" stroke="${muted}" stroke-width="2"/>
      <circle cx="${x(a)}" cy="${y}" r="7" fill="${tone[v.award_eligibility]}" stroke="${surface}" stroke-width="2"/>
      ${Math.abs(x(a) - x(b)) > 60 ? `<text class="axis-label" x="${x(b)}" y="${y - 12}" text-anchor="middle">${kmoney(b)}</text>` : ""}
      <text class="val-label" x="${x(a)}" y="${y - 12}" text-anchor="middle">${money(a)}</text>
      <text class="val-label" x="${W - right + 16}" y="${y + 4}">${ic} ${label}</text>
      <rect class="hit" x="0" y="${y - rowH / 2}" width="${W}" height="${rowH}" data-tip="${esc(JSON.stringify({
        t: v.vendor_name, l: [["Base bid", money(b)], ["Adjustments", "+" + money(a - b)], ["Leveled total", money(a)], ["Eligibility", label]],
        n: v.eligibility_reason }))}"/>`;
  });
  host.innerHTML = `<svg width="${W}" height="${H}" role="img" aria-label="Base bid versus leveled total per bidder">${g}</svg>`;
}

/* ---------- 3. risk ---------- */
function renderRisk() {
  if (!S.risk) return renderEmpty();
  const R = S.risk.result;
  const cards = R.items.map((it) => {
    const f = it.forecast;
    const acts = it.actions.map((a) => `<li><div>${esc(a.action)}${a.needs_approval ? '<span class="appr">NEEDS SIGN-OFF</span>' : ""}
        <div class="trig">Because: ${esc(a.trigger)}</div></div>
      <div class="after">${a.p_late_after != null ? `P(late) after<br><b>${pct(a.p_late_after)}</b>` : ""}${a.cost_usd != null ? `<br>cost ${a.cost_usd >= 0 ? "+" : ""}${money(a.cost_usd)}` : ""}</div></li>`).join("");
    const stats = f ? `<div class="stats">
        <div class="stat"><b>${pct(it.p_late)}</b><span>P(late)</span></div>
        <div class="stat"><b>${fmtDate(it.need_by)}</b><span>Needed on site</span></div>
        <div class="stat"><b>${fmtDate(f.arrival_p50)}</b><span>Likely arrival (P50)</span></div>
        <div class="stat"><b>${fmtDate(f.arrival_p90)}</b><span>Late case (P90)</span></div>
        <div class="stat"><b>${it.total_float_days ?? "–"} d</b><span>Float</span></div>
        <div class="stat"><b>${it.expected_critical_slip_days != null ? Math.round(it.expected_critical_slip_days) + " d" : "–"}</b><span>Exp. slip past float</span></div>
      </div>` : "";
    const drivers = f ? `<details><summary class="meta">Forecast drivers and assumptions (${f.history_n} history records, confidence ${pct(f.confidence)})</summary>
      <ul class="why-list">${f.drivers.concat(f.assumptions.map((a) => "Assumption: " + a)).map((d) => `<li>${esc(d)}</li>`).join("")}</ul>
      <div class="srcs">${f.sources.filter((s) => ["procurement_log", "schedule", "bid_vendor_a_northbridge", "bid_vendor_b_calder", "bid_vendor_c_westmark"].includes(s.doc_id)).map(srcChip).join("")}
      <span class="meta">+ ${f.sources.filter((s) => s.doc_id === "lead_time_history" || s.doc_id === "submittal_cycles").length} history rows</span></div></details>` : "";
    return `<div class="card rcard">
      <div class="r-head"><span class="rank">#${it.rank}</span>${pill(it.severity)}<span class="tag">${esc(it.tag)}</span><span class="desc">${esc(it.description)}</span>
        ${f && f.vendor ? `<span class="meta">· ${esc(f.vendor)}${f.quoted_weeks ? `, quoted ${f.quoted_weeks[0]}-${f.quoted_weeks[1]} wks` : ""}</span>` : ""}</div>
      ${stats}
      <ul class="why-list">${it.reasons.map((r) => `<li>${esc(r)}</li>`).join("")}</ul>
      ${acts ? `<div class="sub-h">Actions, each tested on the same simulation</div><ul class="actions">${acts}</ul>` : ""}
      ${drivers}
    </div>`;
  }).join("");
  return `<p class="lede">Schedule and procurement log are linked by equipment tag. Each item's arrival is simulated 4,000 times
    from the vendor's quote, how much quotes for that equipment have slipped, and whether the submittal clock has started.
    No language model here: same inputs, same answer, $0.</p>
    <div class="card chart-card"><div class="legend">
      <span><i class="lg-bar" style="background:var(--critical)"></i>Arrival range P10-P90 · high risk</span>
      <span><i class="lg-bar" style="background:var(--warning)"></i>medium</span>
      <span><i class="lg-bar" style="background:var(--good)"></i>low</span>
      <span><i class="lg-dot" style="background:var(--ink)"></i>Likely arrival (P50)</span>
      <span><i class="lg-tick"></i>Needed on site</span></div>
      <div id="ranges"></div></div>
    <div class="section-title">Ranked: what will really hold up the project</div>${cards}`;
}

function drawRanges() {
  const host = $("#ranges");
  if (!host || !S.risk) return;
  const items = S.risk.result.items.filter((i) => i.forecast && i.forecast.arrival_p50);
  const d = (iso) => new Date(iso + "T00:00:00").getTime();
  const asOf = d(S.risk.result.as_of);
  const all = items.flatMap((i) => [d(i.forecast.arrival_p10), d(i.forecast.arrival_p90), d(i.need_by)]).concat([asOf]);
  const lo = new Date(Math.min(...all)); lo.setDate(1);
  const hi = new Date(Math.max(...all)); hi.setMonth(hi.getMonth() + 1, 1);
  const W = host.clientWidth || 900, rowH = 40, top = 22, left = 230, right = 90, H = top + items.length * rowH + 28;
  const x = (t) => left + ((t - lo.getTime()) / (hi.getTime() - lo.getTime())) * (W - left - right);
  const tone = { high: CSS("--critical"), medium: CSS("--warning"), low: CSS("--good") };
  const surface = CSS("--surface"), ink = CSS("--ink"), muted = CSS("--muted");
  let g = "";
  const m = new Date(lo);
  while (m <= hi) {
    const t = m.getTime();
    if (m.getMonth() % 3 === 0) {
      g += `<line class="grid" x1="${x(t)}" x2="${x(t)}" y1="${top - 6}" y2="${H - 24}"/>
        <text class="axis-label" x="${x(t)}" y="${H - 8}" text-anchor="middle">${m.toLocaleDateString("en-US", { month: "short", year: "numeric" })}</text>`;
    }
    m.setMonth(m.getMonth() + 1);
  }
  g += `<line x1="${x(asOf)}" x2="${x(asOf)}" y1="${top - 10}" y2="${H - 24}" stroke="${muted}" stroke-dasharray="3 3"/>
    <text class="axis-label" x="${x(asOf)}" y="${top - 12}" text-anchor="middle">today</text>`;
  items.forEach((it, i) => {
    const f = it.forecast, y = top + i * rowH + rowH / 2;
    const a = x(d(f.arrival_p10)), b = x(d(f.arrival_p90)), c = x(d(f.arrival_p50)), n = x(d(it.need_by));
    g += `<text class="row-label" x="0" y="${y - 2}">${esc(it.tag)}</text>
      <text class="axis-label" x="0" y="${y + 12}">${esc(it.description.slice(0, 32))}</text>
      <rect x="${a}" y="${y - 4}" width="${Math.max(4, b - a)}" height="8" rx="4" fill="${tone[it.severity]}"/>
      <line x1="${n}" x2="${n}" y1="${y - 11}" y2="${y + 11}" stroke="${ink}" stroke-width="2"/>
      <circle cx="${c}" cy="${y}" r="5" fill="${ink}" stroke="${surface}" stroke-width="2"/>
      <text class="val-label" x="${W - right + 12}" y="${y + 4}">${pct(it.p_late)} late</text>
      <rect class="hit" x="0" y="${y - rowH / 2}" width="${W}" height="${rowH}" data-tip="${esc(JSON.stringify({
        t: `${it.tag} · ${it.severity} risk`,
        l: [["Needed on site", fmtDate(it.need_by)], ["Arrival P10", fmtDate(f.arrival_p10)], ["Arrival P50", fmtDate(f.arrival_p50)],
            ["Arrival P90", fmtDate(f.arrival_p90)], ["P(late)", pct(it.p_late)], ["Float", (it.total_float_days ?? 0) + " days"]] }))}"/>`;
  });
  host.innerHTML = `<svg width="${W}" height="${H}" role="img" aria-label="Forecast arrival range against need-by date per item">${g}</svg>`;
}

/* ---------- 4. trail ---------- */
function renderTrail() {
  const envs = [];
  if (S.requirements) envs.push(["Spec requirements (shared by all vendors)", S.requirements]);
  for (const v of S.project.vendors) if (S.compliance[v.vendor_id]) envs.push(["Spec compliance · " + v.name, S.compliance[v.vendor_id]]);
  if (S.leveling) envs.push(["Bid leveling", S.leveling]);
  if (S.risk) envs.push(["Delivery risk", S.risk]);
  if (!envs.length) return renderEmpty();
  const tot = envs.reduce((a, [, e]) => ({ cost: a.cost + (e.meta.cost_usd || 0), calls: a.calls + (e.meta.llm_calls || 0) }), { cost: 0, calls: 0 });
  return `<p class="lede">Every specialist returns the same structured Envelope that Amber receives over MCP: result, sources,
    confidence, whether a person must decide, and what it cost. Each run is also appended to <code>runs/actions.jsonl</code>.</p>
    <div class="card" style="margin-bottom:14px"><div class="kv"><span>Specialist runs <b>${envs.length}</b></span><span>Model calls <b>${tot.calls}</b></span><span>Total cost <b>$${tot.cost.toFixed(2)}</b></span></div></div>
    ${envs.map(([name, e]) => `<div class="card trail-row" style="margin-bottom:12px">
      <div><b>${esc(name)}</b><div class="meta">${esc(e.run_id || "")}</div></div>
      <div><div class="kv"><span>Model <b>${esc(e.meta.model)}</b></span><span>Calls <b>${e.meta.llm_calls}</b></span>
        <span>Tokens <b>${e.meta.input_tokens.toLocaleString()} in / ${e.meta.output_tokens.toLocaleString()} out</b></span>
        <span>Cost <b>$${(e.meta.cost_usd || 0).toFixed(2)}</b></span><span>Time <b>${e.meta.latency_s} s</b></span>
        <span>Sources <b>${e.sources.length}</b></span><span>Confidence <b>${pct(e.confidence)}</b></span></div>
        ${e.needs_human ? `<div class="human"><b>Hand-off to a person</b><ul>${e.human_review_reasons.slice(0, 8).map((r) => `<li>${esc(r)}</li>`).join("")}${e.human_review_reasons.length > 8 ? `<li>… ${e.human_review_reasons.length - 8} more</li>` : ""}</ul></div>` : ""}
        <details><summary class="meta" style="margin-top:8px">Raw JSON envelope</summary><pre>${esc(JSON.stringify(e, null, 2))}</pre></details></div>
      <div>${e.needs_human ? '<span class="pill s-warning"><span class="dot"></span><span class="ic">?</span>Person decides</span>'
        : '<span class="pill s-good"><span class="dot"></span><span class="ic">✓</span>No hand-off</span>'}</div></div>`).join("")}`;
}

/* ---------- documents ---------- */
function highlight(text, quote) {
  const out = esc(text);
  if (!quote) return out;
  const frags = quote.split(/\.\.\.|…/).map((q) => q.trim()).filter((q) => q.length > 3);
  let html = out;
  for (const q of frags) {
    const toks = q.toLowerCase().match(/[a-z0-9]+/g);
    if (!toks || !toks.length) continue;
    const re = new RegExp(toks.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("[^a-z0-9]+"), "i");
    html = html.replace(re, (m) => `<mark>${m}</mark>`);
  }
  return html;
}
async function showDoc(src) {
  const d = await call("GET", "/api/doc?id=" + encodeURIComponent(src.doc_id)).catch((e) => ({ error: e.message }));
  if (d.error) { toast(d.error); return; }
  let body;
  if (d.kind === "table") {
    const lines = d.pages[0].trim().split(/\r?\n/);
    const head = lines[0].split(",");
    body = `<table class="csv"><thead><tr><th>row</th>${head.map((h) => `<th>${esc(h)}</th>`).join("")}</tr></thead><tbody>${
      lines.slice(1).map((ln, i) => `<tr class="${i + 2 === src.row ? "hl" : ""}" ${i + 2 === src.row ? 'id="hit"' : ""}><td>${i + 2}</td>${ln.split(",").map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
  } else {
    body = d.pages.map((p, i) => {
      const n = i + 1, isPage = n === src.page;
      return `<div class="page" ${isPage ? 'id="hit"' : ""}><div class="page-n">Page ${n}${isPage ? " · cited" : ""}</div><pre class="page-body">${isPage ? highlight(p, src.quote) : esc(p)}</pre></div>`;
    }).join("");
  }
  const status = !src.quote && !src.row ? '<span>Uploaded document, as the specialists will read it.</span>'
    : src.verified === false ? '<span class="notverified">✕ This quote was NOT found in the document and was not trusted.</span>'
    : '<span class="verified">✓ Quote verified in this document.</span>';
  const origin = d.source_url ? `<p class="meta">Fetched from <a href="${esc(d.source_url)}" target="_blank" rel="noopener noreferrer">${esc(d.source_url.length > 70 ? d.source_url.slice(0, 70) + "…" : d.source_url)}</a></p>` : "";
  pushDrawer(`${d.title}`, `<p class="meta">${status} ${src.page ? "Page " + src.page : src.row ? "Row " + src.row : ""}</p>${origin}${body}`);
  const hit = $("#drawerBody mark") || $("#hit");
  if (hit) hit.scrollIntoView({ block: "center" });
}

/* ---------- drawer ---------- */
function openDrawer(title, html) { drawerStack = [[title, html]]; paintDrawer(); }
function pushDrawer(title, html) {
  if (!$("#drawer").classList.contains("open")) drawerStack = [];
  drawerStack.push([title, html]); paintDrawer();
}
function paintDrawer() {
  const [title, html] = drawerStack[drawerStack.length - 1];
  $("#drawerTitle").textContent = title;
  $("#drawerBody").innerHTML = html;
  $("#drawerBody").scrollTop = 0;
  $("#drawerBack").hidden = drawerStack.length < 2;
  $("#drawer").classList.add("open"); $("#drawer").setAttribute("aria-hidden", "false");
  $("#scrim").hidden = false;
}
function closeDrawer() {
  $("#drawer").classList.remove("open"); $("#drawer").setAttribute("aria-hidden", "true");
  $("#scrim").hidden = true; drawerStack = [];
}

/* ---------- render ---------- */
function render() {
  renderHeader();
  document.querySelectorAll(".step").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  const empty = !Object.keys(S.compliance).length && !S.leveling && !S.risk;
  $("#main").innerHTML = tab === "upload" ? renderUpload() : empty ? renderEmpty() :
    tab === "leveling" && !S.leveling && !S.can.leveling ? renderUnavailable("Bid leveling needs the engineer’s scope checklist and at least one seller’s bid") :
    tab === "risk" && !S.risk && !S.can.risk ? renderUnavailable("Delivery risk needs a schedule and a procurement log") :
    tab === "compliance" ? renderCompliance() : tab === "leveling" ? renderLeveling() : tab === "risk" ? renderRisk() : renderTrail();
  if (tab === "leveling") drawDumbbell();
  if (tab === "risk") drawRanges();
}

/* ---------- runs ---------- */
async function replay() {
  busy = true; renderHeader();
  try { S = await call("POST", "/api/replay"); } catch (e) { toast(e.message); }
  busy = false; render();
}

async function runLive() {
  if (S.locked) { tab = "upload"; render(); toast("Enter the access code to run Claude live."); return; }
  const vs = S.project.vendors, nb = S.can.leveling ? vs.filter((v) => v.bid).length : 0;
  const parts = [`${vs.length} compliance check${vs.length === 1 ? "" : "s"}`].concat(nb ? ["bid leveling"] : [], S.can.risk ? ["delivery risk"] : []);
  const ok = confirm(`Run the specialists now with Claude?\n\n${parts.join(", then ")}.\nAbout ${vs.length + 1 + nb} model calls, roughly $${(0.15 * vs.length + 0.07 * nb + 0.02).toFixed(2)} and ${Math.max(1, Math.round((vs.length + 1 + nb) * 0.5))}-${Math.round((vs.length + 1 + nb) * 0.7) + 1} minutes.`);
  if (!ok) return;
  busy = true;
  const steps = vs.map((v) => ({ label: "Compliance · " + v.name, run: () => call("POST", "/api/run/compliance", { vendor_id: v.vendor_id }), tab: "compliance" }))
    .concat(nb ? [{ label: "Bid leveling", run: () => call("POST", "/api/run/leveling"), tab: "leveling" }] : [],
            S.can.risk ? [{ label: "Lead time + delivery risk", run: () => call("POST", "/api/run/risk"), tab: "risk" }] : []);
  const prog = $("#progress");
  prog.hidden = false;
  const state = steps.map(() => "pending");
  const t0 = Date.now();
  const paint = (i) => {
    prog.innerHTML = steps.map((s, k) => `<span class="pstep ${state[k]}">${state[k] === "running" ? '<span class="spinner"></span>' : state[k] === "done" ? "✓" : state[k] === "failed" ? "✕" : "○"} ${esc(s.label)}${state[k] === "running" ? ` <span class="meta tabnum">${Math.round((Date.now() - t0) / 1000)} s</span>` : ""}</span>`).join("");
  };
  const timer = setInterval(paint, 1000);
  try {
    S = await call("POST", "/api/reset"); tab = "compliance"; render();
    for (let i = 0; i < steps.length; i++) {
      state[i] = "running"; paint(i);
      S = await steps[i].run();
      state[i] = "done"; tab = steps[i].tab; render(); paint(i);
    }
  } catch (e) {
    const i = state.indexOf("running"); if (i >= 0) state[i] = "failed"; paint(i);
    toast("Run failed: " + e.message);
  }
  clearInterval(timer);
  busy = false; renderHeader();
  setTimeout(() => { prog.hidden = true; }, 4000);
}

/* ---------- events ---------- */
document.addEventListener("click", (ev) => {
  const c = ev.target.closest(".clamp");
  if (c) { c.classList.toggle("open"); return; }
  const t = ev.target.closest("[data-tab],[data-filter],[data-finding],[data-src],[data-act],[data-remove]");
  if (!t) return;
  if (t.dataset.remove) {
    if (!confirm("Remove this seller and their uploaded files?")) return;
    call("POST", "/api/upload/remove_vendor", { vendor_id: t.dataset.remove }).then((j) => { S = j; render(); }).catch((e) => toast(e.message));
  }
  else if (t.dataset.act === "demo") {
    call("POST", "/api/project/demo").then((j) => { S = j; tab = "compliance"; render(); }).catch((e) => toast(e.message));
  }
  else if (t.dataset.tab) { tab = t.dataset.tab; render(); }
  else if (t.dataset.filter) { filter = t.dataset.filter; render(); }
  else if (t.dataset.finding) { const [vid, rid] = t.dataset.finding.split("|"); showFinding(vid, rid); }
  else if (t.dataset.src) { showDoc(JSON.parse(t.dataset.src)); }
  else if (t.dataset.act === "replay") replay();
  else if (t.dataset.act === "live") runLive();
});
document.addEventListener("submit", (ev) => {
  if (ev.target.matches("#fProject,#fVendor")) { ev.preventDefault(); submitForm(ev.target); }
  else if (ev.target.matches("#fUnlock")) { ev.preventDefault(); unlock(ev.target); }
});
$("#btnReplay").addEventListener("click", replay);
$("#btnLive").addEventListener("click", runLive);
$("#drawerClose").addEventListener("click", closeDrawer);
$("#scrim").addEventListener("click", closeDrawer);
$("#drawerBack").addEventListener("click", () => { drawerStack.pop(); paintDrawer(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });

const tip = $("#tooltip");
document.addEventListener("mousemove", (e) => {
  const h = e.target.closest("[data-tip]");
  if (!h) { tip.hidden = true; return; }
  const d = JSON.parse(h.dataset.tip);
  tip.innerHTML = `<div style="font-weight:600;margin-bottom:4px">${esc(d.t)}</div>${d.l.map(([k, v]) => `<div style="display:flex;justify-content:space-between;gap:14px"><span class="meta">${esc(k)}</span><b>${esc(v)}</b></div>`).join("")}${d.n ? `<div class="meta" style="margin-top:4px">${esc(d.n)}</div>` : ""}`;
  tip.hidden = false;
  const x = Math.min(e.clientX + 14, window.innerWidth - tip.offsetWidth - 8);
  const y = Math.min(e.clientY + 14, window.innerHeight - tip.offsetHeight - 8);
  tip.style.left = x + "px"; tip.style.top = y + "px";
});
window.addEventListener("resize", () => { if (tab === "leveling") drawDumbbell(); if (tab === "risk") drawRanges(); });

(async () => {
  S = await call("GET", "/api/state");
  // links from the home page: /app#upload opens Documents, /app#demo loads the recorded run
  const want = location.hash.slice(1);
  if (want === "upload") tab = "upload";
  render();
  if (want === "demo") {
    if (S.source !== "demo") S = await call("POST", "/api/project/demo");
    if (S.mode === "empty" && S.can.replay) await replay(); else render();
  }
  if (want) history.replaceState(null, "", "/app");
})();
window.addEventListener("hashchange", () => {
  if (location.hash === "#upload") { tab = "upload"; render(); history.replaceState(null, "", "/app"); }
  else if (location.hash === "#demo") location.reload();
});

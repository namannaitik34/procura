/* Procura demo UI - vanilla JS, no build step. Renders the specialists' Envelopes. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
// Amounts are shown in the bids' own currency (bid leveling reports it); never converted.
const CUR_SYM = { USD: "$", EUR: "€", GBP: "£", INR: "₹", UAH: "₴", RUB: "₽", PLN: "zł ", CHF: "CHF ", CZK: "Kč ", SEK: "kr ", NOK: "kr ", DKK: "kr " };
const curSym = () => {
  const c = S && S.leveling && S.leveling.result && S.leveling.result.currency;
  return !c || c === "USD" ? "$" : c === "MIXED" ? "" : (CUR_SYM[c] || c + " ");
};
const money = (v) => v == null ? "–" : (v < 0 ? "-" : "") + curSym() + Math.round(Math.abs(v)).toLocaleString("en-US");
const kmoney = (v) => curSym() + (v / 1000).toLocaleString("en-US", { maximumFractionDigits: 0 }) + "k";
const pct = (v) => v == null ? "–" : Math.round(v * 100) + "%";
const fmtDate = (iso) => iso ? new Date(iso + "T00:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }) : "–";

let S = null;            // server state
let tab = "compliance";
let filter = "all";
let busy = false;
let runCtl = null;       // the live run in progress (AbortController), so it can be stopped
const STOPPED = "stopped";
const progClose = () => '<button class="icon-btn pclose" data-do="closeprog" aria-label="Close" title="Close">✕</button>';
function stopRun() { if (runCtl) runCtl.abort(STOPPED); }
/* Before switching project: a run in progress belongs to the old one, so stop it (after asking). */
async function leaveRun() {
  if (!runCtl) return true;
  if (!confirm("A run is still in progress. Stop it and continue?\n\nSteps already finished are kept; the step running now is cancelled.")) return false;
  stopRun();
  for (let i = 0; i < 50 && runCtl; i++) await new Promise((r) => setTimeout(r, 20));
  return true;
}
let recent = null;       // uploaded projects on this computer (loaded on the Documents tab)
let buyerOpen = false;   // keep the "Your own requirements" panel open after adding one
let lang = "local";      // results language: "local" = the documents' language (when not English), or "en"

/* ---------- results language: the documents' own language, or English ---------- */
const LANG_NAME = { de: "Deutsch", ru: "Русский", uk: "Українська", fr: "Français", es: "Español", it: "Italiano", pl: "Polski", nl: "Nederlands", pt: "Português", cs: "Čeština" };
const L10N = {
  de: { complies: "Erfüllt", deviates: "Abweichung", missing: "Fehlt", needs_review: "Prüfen", approve: "Freigabe", approve_as_noted: "Freigabe mit Anmerkungen", revise_and_resubmit: "Überarbeiten", reject: "Ablehnen" },
  ru: { complies: "Соответствует", deviates: "Отклонение", missing: "Отсутствует", needs_review: "Проверить", approve: "Утвердить", approve_as_noted: "Утвердить с замечаниями", revise_and_resubmit: "Доработать", reject: "Отклонить" },
  uk: { complies: "Відповідає", deviates: "Відхилення", missing: "Відсутнє", needs_review: "Перевірити", approve: "Затвердити", approve_as_noted: "Затвердити із зауваженнями", revise_and_resubmit: "Доопрацювати", reject: "Відхилити" },
  fr: { complies: "Conforme", deviates: "Écart", missing: "Manquant", needs_review: "À vérifier", approve: "Approuver", approve_as_noted: "Approuver avec réserves", revise_and_resubmit: "À réviser", reject: "Rejeter" },
  es: { complies: "Cumple", deviates: "Desviación", missing: "Falta", needs_review: "Revisar", approve: "Aprobar", approve_as_noted: "Aprobar con observaciones", revise_and_resubmit: "Revisar y reenviar", reject: "Rechazar" },
  it: { complies: "Conforme", deviates: "Difformità", missing: "Mancante", needs_review: "Da verificare", approve: "Approvare", approve_as_noted: "Approvare con note", revise_and_resubmit: "Rivedere", reject: "Respingere" },
  pl: { complies: "Zgodne", deviates: "Odstępstwo", missing: "Brak", needs_review: "Do weryfikacji", approve: "Zatwierdzić", approve_as_noted: "Zatwierdzić z uwagami", revise_and_resubmit: "Poprawić", reject: "Odrzucić" },
  nl: { complies: "Voldoet", deviates: "Afwijking", missing: "Ontbreekt", needs_review: "Controleren", approve: "Goedkeuren", approve_as_noted: "Goedkeuren met opmerkingen", revise_and_resubmit: "Herzien", reject: "Afwijzen" },
};
function docLang() {
  for (const env of Object.values((S && S.compliance) || {})) { const l = env.result && env.result.language; if (l) return l; }
  return null;
}
const local = () => (lang === "local" ? docLang() : null);   // the language to show results in, or null = English
const attrOf = (r) => (local() && r.attribute_local) || r.attribute;
const explOf = (f) => (local() && f.explanation_local) || f.explanation;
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
  meets: ["good", "✓", "Meets"],
  fails: ["critical", "✕", "Fails"],
  expires_early: ["serious", "⏱", "Expires too soon"],
  prequalified: ["good", "✓", "Pre-qualified"],
  not_prequalified: ["critical", "✕", "Not pre-qualified"],
  likely_equivalent: ["good", "✓", "Likely equivalent"],
  unconfirmed: ["warning", "?", "Unconfirmed"],
  falls_short: ["critical", "✕", "Falls short"],
  fits: ["good", "✓", "Fits"],
  check: ["warning", "?", "Check"],
};
const SEV_RISK = { high: "critical", medium: "serious", low: "neutral" };
const CSS = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

function pill(key, extra = "", asButton = "") {
  const [tone, ic, en] = STATUS[key] || ["neutral", "•", key];
  const l = local();
  const label = (l && L10N[l] && L10N[l][key]) || en;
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
async function call(method, url, body, signal) {
  const r = await fetch(url, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined, signal });
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}
function toast(msg, long = false) {
  document.querySelectorAll(".toast").forEach((old) => old.remove());
  const t = document.createElement("div");
  t.className = "toast"; t.textContent = msg; document.body.appendChild(t);
  setTimeout(() => t.remove(), long ? 15000 : 6000);
}

/* ---------- header ---------- */
function renderHeader() {
  const p = S.project;
  const n = p.vendors.length;
  $("#project").innerHTML = `<span class="proj-k">${S.source === "upload" ? '<span class="own">Yours</span>' : "Demo"}</span>
    <span class="p-name">${esc(p.name)}</span>`;
  $("#project").title = `${p.name}${p.package && p.package !== p.name ? " · " + p.package : ""} · ${n} seller${n === 1 ? "" : "s"} · as of ${fmtDate(p.as_of)}`;
  // recorded demo projects: one key each, shown only while a demo (not an upload) is open
  const ds = $("#demoSwitch"), demos = S.demos || [];
  ds.hidden = S.source !== "demo" || demos.length < 2;
  ds.innerHTML = demos.map((d) => `<button class="dkey${d.id === S.demo_id ? " on" : ""}" data-demo="${esc(d.id)}" aria-pressed="${d.id === S.demo_id}"
    title="${esc(d.name)} · ${esc(d.package)}${d.note ? " · " + esc(d.note) : ""}" ${busy ? "disabled" : ""}><span class="dled"></span>${esc(d.short)}</button>`).join("");
  const chip = $("#modeChip");
  chip.className = "mode-chip" + (S.mode === "live" ? " live" : "");
  chip.textContent = S.mode === "replay" ? S.project.snapshot.label : S.mode === "live" ? `Live · ${S.model}` : "No run loaded";
  $("#btnLive").textContent = runCtl ? "Stop run" : "Run live";
  $("#btnLive").classList.toggle("stop", !!runCtl);
  $("#btnLive").disabled = runCtl ? false : busy || !S.has_key || (!S.can.compliance && !S.locked);
  $("#btnLive").title = !S.has_key ? "No API key in the UI server. Start it with run_ui.ps1 to enter one." :
    S.locked ? "Needs the access code (Documents tab)." :
    !S.can.compliance ? "Add at least one seller's submittal first (Documents tab)." :
    "Run every specialist now";
  $("#btnReplay").disabled = busy || !S.can.replay;
  $("#btnReplay").title = S.can.replay ? "" : "Only the demo project has a recorded run.";
}

/* ---------- page header: title + plain-language explanation for each screen ---------- */
const PAGES = {
  upload: ["Documents", "The engineer uploads the requirements, each seller what they are offering. Upload files or paste public https links."],
  compliance: ["Spec compliance", "Every requirement checked against each seller’s papers. Each quote is verified in the document and numbers are re-checked with units. Click any status for the proof."],
  leveling: ["Bid leveling", "Every offer priced on the same scope. Gaps are priced from what the other bidders charged, never invented, and failed requirements decide who is eligible."],
  prequal: ["Pre-qualification", "Can each seller be awarded at all? Licence, insurance, bonding, safety record and declarations, read from the seller’s company papers. Amounts and expiry dates are checked by code, and documents that disagree go to a person."],
  discover: ["Find alternatives", "When the chosen product is late, find true equivalents from other manufacturers, checked line by line against the spec. When the supplier pool is thin, find new companies from public pages, every claim quoted and checked."],
  risk: ["Delivery risk", "Will each item arrive before it is needed? 4,000 simulations per item from quotes, past delays and approval times. No AI here: $0 and the same answer every time."],
  trail: ["Audit trail", "Every run with its model, cost, time, confidence and the reasons a person must decide: the same structured answer Amber receives."],
};
function renderPageHead() {
  const [t, d] = PAGES[tab] || PAGES.compliance;
  const dl = docLang();
  const sw = dl ? `<div class="langsw" role="group" aria-label="Results language">
      <span class="meta">Results in</span>
      <button data-lang="local" class="${lang === "local" ? "on" : ""}">${esc(LANG_NAME[dl] || dl.toUpperCase())}</button>
      <button data-lang="en" class="${lang === "en" ? "on" : ""}">English</button></div>` : "";
  const mode = S.mode === "replay" ? `<b class="crumb-mode">${esc(S.project.snapshot.label)}</b>` : S.mode === "live" ? `<b class="crumb-mode live">Live · ${esc(S.model)}</b>` : "";
  $("#pagehead").innerHTML = `<div class="ph-text"><div class="crumb"><span class="crumb-k">${S.source === "upload" ? "Your project" : "Demo project"}</span>${esc(S.project.name)}<span>/</span>${esc(t)}${mode}</div>
    <h1>${esc(t)}</h1><p>${esc(d)}</p></div>${sw}`;
}

/* ---------- documents (uploads) ---------- */
const baseName = (rel) => (rel || "").split("/").pop();
const stemOf = (rel) => baseName(rel).replace(/\.[^.]+$/, "");
const fmtSize = (b) => b < 1024 ? `${b} B` : b < 1048576 ? `${Math.round(b / 1024)} KB` : `${(b / 1048576).toFixed(1)} MB`;
const MAX_SELLERS = 6, MAX_MB = 20;
const ACCEPT = { spec: ".pdf,.md,.txt", submittal: ".pdf,.md,.txt", bid: ".pdf,.md,.txt", prequal: ".pdf,.md,.txt", checklist: ".csv,.txt,.json", schedule: ".csv", procurement_log: ".csv" };
const ICONS = {
  up: '<path d="M12 15V4M7 9l5-5 5 5M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4"/>',
  file: '<path d="M14 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8z"/><path d="M14 3v5h5M9 13h6M9 17h4"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  x: '<path d="M6 6l12 12M18 6 6 18"/>',
  pen: '<path d="M4 20h4L19 9l-4-4L4 16z"/>',
  check: '<path d="m5 12 5 5 9-10"/>',
  link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
  arrow: '<path d="M5 12h14M13 6l6 6-6 6"/>',
  folder: '<path d="M3 7a1 1 0 0 1 1-1h5l2 2h9a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/>',
};
const ic = (k) => `<svg class="svgi" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[k]}</svg>`;
let renaming = null;   // seller being renamed in place

function initials(name) {
  const w = String(name).replace(/^(bidder|seller|vendor|supplier)\s*\d*\s*[—–:-]\s*/i, "").replace(/["“”«»]/g, "")
    .split(/\s+/).filter((x) => /[\p{L}\d]/u.test(x) && !/^(llc|ltd|inc|gmbh|tov|тов|the|and|of)$/i.test(x));
  return ((w[0] || "?")[0] + (w[1] ? w[1][0] : "")).toUpperCase();
}

/* A drop zone: drag a file in, click to browse, or switch to "paste a link". */
function dropzone(name, label, { hint = "", required = false } = {}) {
  const types = ACCEPT[name].replaceAll(".", "").toUpperCase().split(",").join(" · ");
  return `<div class="dzf" data-dzf="${name}">
    <div class="dzf-head"><span class="flabel">${esc(label)}${required ? ' <i class="req">required</i>' : ""}</span>
      <button type="button" class="linkbtn" data-dzmode>${ic("link")}<span>Paste a link</span></button></div>
    <label class="dz"><input type="file" name="${name}" accept="${ACCEPT[name]}" aria-label="${esc(label)}">
      ${ic("up")}<span><b>Drop a file here</b> or <u>browse</u><small>${types} · up to ${MAX_MB} MB</small></span></label>
    <div class="dz-chip" hidden></div>
    <div class="dz-url" hidden><input type="url" name="${name}_url" inputmode="url" autocomplete="off"
      placeholder="https://…/document.pdf, or a public web page" aria-label="${esc(label)} link"></div>
    ${hint ? `<div class="fhelp">${hint}</div>` : ""}</div>`;
}
function dzCheck(input) {
  const f = input.files[0];
  if (!f) return null;
  const ext = "." + f.name.split(".").pop().toLowerCase();
  const bad = !input.accept.split(",").includes(ext) ? `${f.name}: use ${input.accept.replaceAll(",", ", ")}`
    : f.size > MAX_MB * 1048576 ? `${f.name} is ${fmtSize(f.size)}; the limit is ${MAX_MB} MB.` : f.size === 0 ? `${f.name} is empty.` : "";
  if (bad) { toast(bad); input.value = ""; return null; }
  return f;
}
function dzShow(dzf, file) {
  const chip = dzf.querySelector(".dz-chip");
  dzf.querySelector(".dz").hidden = !!file;
  chip.hidden = !file;
  dzf.classList.remove("missing");
  if (file) chip.innerHTML = `<span class="dz-fic">${ic("file")}</span><span class="nm" title="${esc(file.name)}">${esc(file.name)}</span>
    <span class="meta">${fmtSize(file.size)}</span><button type="button" class="icon-btn" data-dzclear aria-label="Remove file">${ic("x")}</button>`;
}
function dzMode(dzf, toLink) {
  const file = dzf.querySelector("input[type=file]"), url = dzf.querySelector(".dz-url");
  file.value = ""; dzShow(dzf, null);
  url.hidden = !toLink; dzf.querySelector(".dz").hidden = toLink;
  const ui = url.querySelector("input");
  if (toLink) ui.focus(); else ui.value = "";
  dzf.querySelector("[data-dzmode] span").textContent = toLink ? "Upload a file instead" : "Paste a link";
  dzf.querySelector("[data-dzmode]").dataset.on = toLink ? "1" : "";
}

/* ---------- dialogs ---------- */
function dialog() {
  let d = $("#dlg");
  if (!d) {
    d = document.createElement("dialog"); d.id = "dlg"; d.className = "dlg";
    d.addEventListener("click", (e) => { if (e.target === d && !busy) d.close(); });   // click outside closes
    d.addEventListener("cancel", (e) => { if (busy) e.preventDefault(); });            // no Esc mid-upload
    document.body.appendChild(d);
  }
  return d;
}
function openDialog(html) {
  const d = dialog(); d.innerHTML = html;
  if (!d.open) d.showModal();
  d.querySelector("input:not([type=hidden]):not([type=radio]):not([type=checkbox])")?.focus();
  return d;
}
const closeDialog = () => { const d = $("#dlg"); if (d && d.open) d.close(); };
const dlgHead = (title, sub) => `<header class="dlg-head"><div><h3>${title}</h3>${sub ? `<p class="meta">${sub}</p>` : ""}</div>
  <button type="button" class="icon-btn" data-do="dlgclose" aria-label="Close">${ic("x")}</button></header>`;
const progressBar = () => `<div class="upbar" hidden><div class="upbar-track"><i></i></div><span class="meta"></span></div>`;

function priceChoice(cur) {
  const opt = (v, l, d) => `<label class="seg-opt"><input type="radio" name="price" value="${v}" ${cur === v ? "checked" : ""}>
    <span><b>${l}</b><small>${d}</small></span></label>`;
  return `<fieldset class="seg"><legend class="flabel">Price offer</legend><div class="seg-row">
      ${opt("same", "In the submittal", "The same file has the prices")}
      ${opt("file", "Separate file", "A quote or bid document")}
      ${opt("none", "Not yet", "Bid leveling skips this seller")}</div>
    <div data-price-file ${cur === "file" ? "" : "hidden"}>${dropzone("bid", "Price offer file")}</div></fieldset>`;
}

function papersChoice(cur) {
  const opt = (v, l, d) => `<label class="seg-opt"><input type="radio" name="papers" value="${v}" ${cur === v ? "checked" : ""}>
    <span><b>${l}</b><small>${d}</small></span></label>`;
  return `<fieldset class="seg"><legend class="flabel">Company papers <i class="opt">for pre-qualification</i></legend><div class="seg-row">
      ${opt("file", "Separate file", "Insurance, bonding, safety, licence")}
      ${opt("same", "In the submittal", "The same file has them")}
      ${opt("none", "Not yet", "Pre-qualification skips this seller")}</div>
    <div data-papers-file ${cur === "file" ? "" : "hidden"}>${dropzone("prequal", "Company papers file", { hint: "Questionnaire, insurance certificate, bonding letter, safety record (EMR), declarations: one file." })}</div></fieldset>`;
}
const papersOf = (v) => !v.prequal ? "none" : v.prequal === v.submittal ? "same" : "file";
function papersForm(v) {
  const cur = papersOf(v);
  return `<form id="fPapers" class="dlg-form" data-vid="${esc(v.vendor_id)}" novalidate>
    ${dlgHead("Company papers", esc(v.name))}
    ${cur === "file" ? `<p class="meta">Current file: ${srcChip({ doc_id: stemOf(v.prequal) })}. Choose a new file to replace it.</p>` : ""}
    ${papersChoice(cur)}
    ${progressBar()}
    <footer class="dlg-foot"><span class="meta">This seller’s pre-qualification runs again with the new papers.</span><span class="grow"></span>
      <button type="button" class="btn" data-do="dlgclose">Cancel</button><button type="submit" class="btn primary">Save</button></footer></form>`;
}

function revisionForm(v) {
  return `<form id="fRevision" class="dlg-form" data-vid="${esc(v.vendor_id)}" novalidate>
    ${dlgHead("Resubmittal", esc(v.name))}
    <p class="meta">The seller’s revised submittal (revision B). It sits beside the current one until you compare the two and choose to use it.</p>
    ${v.revision ? `<p class="meta">Current resubmittal: ${srcChip({ doc_id: stemOf(v.revision) })}. Choose a new file to replace it.</p>` : ""}
    ${dropzone("revision", "Revised submittal", { required: true })}
    ${progressBar()}
    <footer class="dlg-foot">${v.revision ? '<button type="button" class="btn" data-do="revremove" data-vid="' + esc(v.vendor_id) + '">Remove it</button>' : ""}<span class="grow"></span>
      <button type="button" class="btn" data-do="dlgclose">Cancel</button><button type="submit" class="btn primary">Save</button></footer></form>`;
}
async function submitRevision(form, remove = false) {
  if (busy || (!remove && !linksValid(form))) return;
  if (!remove && !hasInput(form, "revision")) return missing(form, "revision", "Add the revised submittal: drop a file or paste a link.");
  const fd = remove ? new FormData() : new FormData(form);
  fd.set("vendor_id", form.dataset.vid);
  if (remove) fd.set("mode", "none");
  busy = true;
  try {
    S = await sendForm("/api/upload/vendor_revision", fd, progressLabel(form));
    busy = false; closeDialog(); render(); toast(remove ? "Resubmittal removed." : "Resubmittal saved. Compare it on the Spec compliance tab.", true);
  } catch (e) { busy = false; const b = form.querySelector(".upbar"); if (b) b.hidden = true; toast(e.message, true); }
}

function sellerForm() {
  const left = MAX_SELLERS - S.project.vendors.length;
  return `<form id="fVendor" class="dlg-form" novalidate>
    ${dlgHead("Add a seller", `${left} of ${MAX_SELLERS} places left`)}
    <label class="field"><span class="flabel">Seller name <i class="opt">optional</i></span>
      <input name="name" maxlength="120" autocomplete="off" placeholder="Leave blank to use the document’s own title"></label>
    ${dropzone("submittal", "Submittal", { required: true, hint: "The product data the seller sent for approval." })}
    ${priceChoice("none")}
    <details class="more"><summary>Company papers <span class="meta">optional · for pre-qualification</span></summary>${papersChoice("none")}</details>
    ${progressBar()}
    <footer class="dlg-foot">${left > 1 ? '<label class="chk-line"><input type="checkbox" name="another"> Add another after this</label>' : ""}
      <span class="grow"></span><button type="button" class="btn" data-do="dlgclose">Cancel</button>
      <button type="submit" class="btn primary">Add seller</button></footer></form>`;
}

function priceForm(v) {
  const cur = !v.bid ? "none" : v.bid === v.submittal ? "same" : "file";
  return `<form id="fPrice" class="dlg-form" data-vid="${esc(v.vendor_id)}" novalidate>
    ${dlgHead("Price offer", esc(v.name))}
    ${cur === "file" ? `<p class="meta">Current file: ${srcChip({ doc_id: stemOf(v.bid) })}. Choose a new file to replace it.</p>` : ""}
    ${priceChoice(cur)}
    ${progressBar()}
    <footer class="dlg-foot"><span class="meta">Bid leveling is cleared and runs again with the new prices.</span><span class="grow"></span>
      <button type="button" class="btn" data-do="dlgclose">Cancel</button><button type="submit" class="btn primary">Save</button></footer></form>`;
}

function projectForm(inDialog) {
  return `<form id="fProject" class="${inDialog ? "dlg-form" : "card start-card"}" novalidate>
    ${inDialog ? dlgHead("New project", "The current project stays saved; reopen it from Recent projects.")
      : `<div class="start-head"><span class="step-n">1</span><div><h3>Start with the specification</h3>
          <p class="meta">The rules every seller must meet. You add the sellers next.</p></div></div>`}
    ${dropzone("spec", "Specification", { required: true, hint: "A PDF with a text layer, Markdown or plain text. Any common language." })}
    <div class="two"><label class="field"><span class="flabel">Project name <i class="opt">optional</i></span>
        <input name="name" maxlength="120" autocomplete="off" placeholder="Defaults to the spec’s file name"></label>
      <label class="field"><span class="flabel">Package <i class="opt">optional</i></span>
        <input name="package" maxlength="160" autocomplete="off" placeholder="e.g. Switchboard MSB-2"></label></div>
    <label class="switch-line"><input type="checkbox" class="switch" name="check_eligibility">
      <span><b>Also check bidder eligibility</b><small>Registration, qualification and signed statements, not only what is offered</small></span></label>
    <details class="more"><summary>More options <span class="meta">scope checklist · delivery risk</span></summary>
      ${dropzone("checklist", "Scope checklist", { hint: "What every bid must price. Leave it empty and Procura builds it from the spec. Or one item per line (<code>Freight to site | 20000</code>), or a CSV with <code>description</code> and <code>allowance_usd</code>." })}
      <div class="two">${dropzone("schedule", "Schedule", { hint: "CSV with <code>equipment_tag</code>, <code>start</code>, <code>total_float_days</code>." })}
        ${dropzone("procurement_log", "Procurement log", { hint: "CSV with <code>tag</code>, <code>po_status</code>, <code>quoted_lead_time</code>…" })}</div>
      <label class="field"><span class="flabel">Equipment tag <i class="opt">optional</i></span><input name="equipment_tag" maxlength="40" placeholder="e.g. MSB-2"></label>
    </details>
    ${progressBar()}
    <div class="dlg-foot${inDialog ? "" : " bare"}">${inDialog ? '<button type="button" class="btn" data-do="dlgclose">Cancel</button>' : ""}
      <span class="grow"></span><button type="submit" class="btn primary">Create project ${ic("arrow")}</button></div></form>`;
}

function recentList(compact) {
  if (recent === null) {
    recent = [];
    call("GET", "/api/projects").then((j) => {
      recent = j.projects || [];
      const el = $("#recentSlot"); if (el) el.outerHTML = recentList(el.dataset.compact === "1");
    }).catch(() => {});
  }
  const others = recent.filter((r) => r.project_id !== S.project.project_id);
  if (compact && !others.length) return `<div id="recentSlot" data-compact="1"></div>`;
  const when = (s) => new Date(s * 1000).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  return `<section class="card recent" id="recentSlot" data-compact="${compact ? 1 : ""}"><div class="label">${compact ? "Other projects" : "Recent projects"}</div>
    ${others.length ? `<ul>${others.slice(0, 6).map((r) => `<li><span class="r-ic">${ic("folder")}</span>
        <div class="grow"><b title="${esc(r.name)}">${esc(r.name)}</b><span class="meta">${r.sellers} seller${r.sellers === 1 ? "" : "s"} · ${esc(when(r.saved))}</span></div>
        <button class="btn small" data-open="${esc(r.project_id)}">Open</button></li>`).join("")}</ul>`
      : `<p class="meta">Projects you create are saved here, so you can reopen them after a restart.</p>`}</section>`;
}

function renderUpload() {
  const p = S.project, own = S.source === "upload";
  if (S.locked) {
    return `<form class="card up-card up-lock" id="fUnlock">
        <div class="up-who"><span class="who-ic">🔒</span><div><h3>Access code needed</h3>
          <div class="meta">Uploads and live runs use the team’s API key, so they are protected on this hosted demo.
          The recorded demo project is open to everyone.</div></div></div>
        <label class="field"><span class="flabel">Access code</span>
          <input name="code" type="password" required autocomplete="off" maxlength="200" placeholder="Code from the Procura team"></label>
        <div class="btns-row"><button class="btn primary" type="submit">Unlock</button>
          <a class="btn" href="/app#demo">Open the recorded demo instead</a></div></form>`;
  }
  if (!own) {
    return `<div class="docs"><div class="demo-note">${ic("file")}<span>You are looking at the built-in demo project; its documents are fixed.
      Start your own below. The demo stays one click away.</span></div>
      <div class="start-grid">${projectForm(false)}${recentList(false)}</div></div>`;
  }

  const vs = p.vendors, priced = vs.filter((v) => v.bid).length, full = vs.length >= MAX_SELLERS;
  const checked = Object.keys(S.compliance).length > 0;
  const stepper = `<ol class="stepper" aria-label="Progress">
    <li class="done">${ic("check")}Specification</li>
    <li class="${vs.length ? "done" : "now"}">${vs.length ? ic("check") : "<span>2</span>"}Sellers</li>
    <li class="${checked ? "done" : vs.length ? "now" : ""}">${checked ? ic("check") : "<span>3</span>"}Run checks</li></ol>`;

  const chip = (rel) => srcChip({ doc_id: stemOf(rel) });
  const projCard = `<section class="card proj-card">
    <div class="pc-main"><span class="doc-ic">${ic("file")}</span><div class="grow">
      <div class="label">Specification</div><b class="pc-name">${esc(p.name)}</b>${p.package && p.package !== p.name ? ` <span class="meta">· ${esc(p.package)}</span>` : ""}
      <div class="pc-files">${chip(p.spec)}
        <span class="pc-sep"></span><span class="meta">Scope checklist</span>
        ${p.checklist ? chip(p.checklist) + (p.checklist_auto ? ' <span class="tag muted">built from the spec</span>' : "") : '<span class="tag muted">built from the spec when needed</span>'}
        ${p.schedule ? `<span class="pc-sep"></span><span class="meta">Delivery risk</span> ${chip(p.schedule)} ${chip(p.procurement_log)}` : ""}</div></div></div>
    <div class="pc-side"><label class="switch-line small"><input type="checkbox" class="switch" id="eligToggle" ${p.check_eligibility ? "checked" : ""} ${busy ? "disabled" : ""}>
        <span><b>Bidder eligibility</b><small>${p.check_eligibility ? "Checked as well" : "Not checked"}</small></span></label>
      <div class="pc-btns"><button class="btn small" data-do="newproject" ${busy ? "disabled" : ""}>${ic("plus")} New project</button>
        <button class="btn small ghost" data-act="demo">Demo</button></div></div></section>`;

  const card = (v) => {
    const r = S.compliance[v.vendor_id]?.result;
    const price = !v.bid ? '<span class="tag muted">None yet</span>' : v.bid === v.submittal ? '<span class="tag">In the submittal</span>' : chip(v.bid);
    const papers = !v.prequal ? '<span class="tag muted">None yet</span>' : v.prequal === v.submittal ? '<span class="tag">In the submittal</span>' : chip(v.prequal);
    const pq = S.prequal[v.vendor_id]?.result;
    const nameEl = renaming === v.vendor_id
      ? `<form class="rename" data-vid="${esc(v.vendor_id)}"><input name="n" value="${esc(v.name)}" maxlength="120" aria-label="Seller name">
          <button class="icon-btn" type="submit" aria-label="Save name">${ic("check")}</button></form>`
      : `<button class="sl-name" data-rename="${esc(v.vendor_id)}" title="Click to rename">${esc(v.name)}${ic("pen")}</button>`;
    const warn = !v.name_warning ? "" : v.doc_title
      ? `<div class="sl-warn">⚠ This file is from <b>${esc(v.doc_title)}</b>, not the name above.
          <button class="linkbtn" data-do="usetitle" data-vid="${esc(v.vendor_id)}">Use the document’s name</button></div>`
      : `<div class="sl-warn">⚠ ${esc(v.name_warning)}</div>`;
    return `<article class="seller${v.name_warning ? " warn" : ""}">
      <div class="sl-top"><span class="avatar">${esc(initials(v.name))}</span><div class="sl-id">${nameEl}
        ${v.doc_title && v.doc_title !== v.name && !v.name_warning ? `<div class="meta sl-doc" title="${esc(v.doc_title)}">Document: “${esc(v.doc_title)}”</div>` : ""}</div>
        <button class="icon-btn danger" data-remove="${esc(v.vendor_id)}" aria-label="Remove ${esc(v.name)}" title="Remove seller" ${busy ? "disabled" : ""}>${ic("x")}</button></div>
      ${warn}
      <dl class="sl-docs"><div><dt>Submittal</dt><dd>${chip(v.submittal)}</dd></div>
        <div><dt>Price offer</dt><dd>${price}<button class="linkbtn" data-do="price" data-vid="${esc(v.vendor_id)}" ${busy ? "disabled" : ""}>Change</button></dd></div>
        <div><dt>Company papers</dt><dd>${papers}<button class="linkbtn" data-do="papers" data-vid="${esc(v.vendor_id)}" ${busy ? "disabled" : ""}>${v.prequal ? "Change" : "Add"}</button></dd></div>
        <div><dt>Resubmittal</dt><dd>${v.revision ? chip(v.revision) : '<span class="tag muted">None</span>'}${S.source === "upload" ? `<button class="linkbtn" data-do="revision" data-vid="${esc(v.vendor_id)}" ${busy ? "disabled" : ""}>${v.revision ? "Change" : "Add"}</button>` : ""}${v.revision ? '<button class="linkbtn" data-tab="compliance">Compare</button>' : ""}</dd></div></dl>
      <div class="sl-foot">${r ? pill(r.recommendation) : `<span class="meta ready">${ic("check")} Ready to check</span>`}${pq ? pill(pq.decision) : ""}</div></article>`;
  };
  const tile = full ? `<div class="add-tile full"><b>${MAX_SELLERS} sellers</b><small>That is the maximum. Remove one to add another.</small></div>`
    : `<button class="add-tile" data-do="addseller" ${busy ? "disabled" : ""}><span class="plus">${ic("plus")}</span>
        <b>Add seller</b><small>or drop one or more files here</small></button>`;

  const nb = priced ? priced + (p.checklist ? 0 : 1) : 0, npq = vs.filter((v) => v.prequal).length;
  const calls = vs.length + 1 + nb + npq, cost = 0.15 * vs.length + 0.07 * nb + 0.06 * npq + 0.02;
  const reason = !vs.length ? "Add at least one seller to run the checks."
    : !S.has_key ? "No API key on this server. Restart the UI with run_ui.ps1 and enter one." : "";
  const what = [`${vs.length} seller${vs.length === 1 ? "" : "s"}`,
    priced ? `bid leveling for ${priced}` : "no bid leveling (no price offers)",
    npq ? `pre-qualification for ${npq}` : "", S.can.risk ? "delivery risk" : "", p.check_eligibility ? "eligibility" : ""].filter(Boolean).join(" · ");
  const runbar = `<div class="runbar${reason ? " off" : ""}"><div class="rb-text"><b>${reason ? "Not ready yet" : "Ready to run"}</b>
      <span class="meta">${reason ? esc(reason) : `${what} · about ${calls} model calls, ~$${cost.toFixed(2)}, ${Math.max(1, Math.round(calls * 0.5))}–${Math.round(calls * 0.7) + 1} min`}</span></div>
    ${checked ? '<button class="btn" data-tab="compliance">View results</button>' : ""}
    ${runCtl ? '<button class="btn stop" data-do="stoprun">Stop run</button>'
      : `<button class="btn primary" data-do="runall" ${reason || busy ? "disabled" : ""}>${checked ? "Run again" : "Run all checks"} ${ic("arrow")}</button>`}</div>`;

  return `<div class="docs">${stepper}${projCard}
    <div class="sec-head"><h2>Sellers <span class="count">${vs.length} / ${MAX_SELLERS}</span></h2>
      ${full ? "" : `<label class="linkbtn">${ic("up")}<span>Add several files at once</span><input type="file" id="bulkIn" multiple accept="${ACCEPT.submittal}" hidden></label>`}</div>
    <div class="seller-grid">${vs.map(card).join("")}${tile}</div>
    ${recentList(true)}
    ${runbar}</div>`;
}

/* ---------- uploads with progress ---------- */
function sendForm(url, fd, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open("POST", url);
    x.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
    x.upload.onload = () => onProgress(1);
    x.onload = () => {
      let j; try { j = JSON.parse(x.responseText); } catch { j = { error: x.statusText || "Upload failed" }; }
      x.status < 300 ? resolve(j) : reject(new Error(j.error || x.statusText));
    };
    x.onerror = () => reject(new Error("Network error: the upload did not reach the server."));
    x.send(fd);
  });
}
function setProgress(form, frac, label) {
  const bar = form.querySelector(".upbar"); if (!bar) return;
  bar.hidden = false; bar.querySelector("i").style.width = Math.round(frac * 100) + "%"; bar.querySelector("span").textContent = label;
}
function hasInput(form, name) {
  return !!(form.querySelector(`input[name="${name}"]`)?.files?.length || form.querySelector(`input[name="${name}_url"]`)?.value.trim());
}
function linksValid(form) {
  for (const i of form.querySelectorAll(".dz-url input")) {
    const v = i.value.trim();
    if (v && !/^https:\/\/\S+$/i.test(v)) { toast("Links must start with https://"); i.focus(); return false; }
  }
  return true;
}
function missing(form, name, msg) {
  const z = form.querySelector(`[data-dzf="${name}"]`);
  z?.classList.remove("missing"); void z?.offsetWidth; z?.classList.add("missing");
  toast(msg);
}
const progressLabel = (form) => (f) => setProgress(form, f, f < 1 ? `Uploading… ${Math.round(f * 100)}%` : "Reading and checking the document…");

async function unlock(form) {
  const btn = form.querySelector("button[type=submit]");
  btn.disabled = true;
  try {
    S = await call("POST", "/api/unlock", { code: form.code.value });
    toast("Unlocked. You can upload documents and run live checks.");
  } catch (e) { toast(e.message); }
  btn.disabled = false; tab = "upload"; render();
}

async function submitUpload(form) {
  if (form.id === "fProject" && !(await leaveRun())) return;
  if (busy || !linksValid(form)) return;
  const isProj = form.id === "fProject";
  if (isProj && !hasInput(form, "spec")) return missing(form, "spec", "Add the specification: drop a file or paste a link.");
  if (!isProj && !hasInput(form, "submittal")) return missing(form, "submittal", "Add the seller’s submittal: drop a file or paste a link.");
  const fd = new FormData(form);
  if (!isProj) {
    const pr = fd.get("price");
    if (pr === "file" && !hasInput(form, "bid")) return missing(form, "bid", "Add the price offer file, or choose another option.");
    if (pr === "same") fd.set("use_as_bid", "on");
    if (pr !== "file") { fd.delete("bid"); fd.delete("bid_url"); }
    const pp = fd.get("papers");
    if (pp === "file" && !hasInput(form, "prequal")) { form.querySelector("details.more").open = true; return missing(form, "prequal", "Add the company papers file, or choose another option."); }
    if (pp === "same") fd.set("prequal_same", "on");
    if (pp !== "file") { fd.delete("prequal"); fd.delete("prequal_url"); }
    fd.delete("price"); fd.delete("papers"); fd.delete("another");
  }
  const again = !isProj && form.another?.checked;
  busy = true;
  const btn = form.querySelector("button[type=submit]"); btn.disabled = true;
  setProgress(form, 0, "Starting…");
  try {
    const j = await sendForm(isProj ? "/api/upload/project" : "/api/upload/vendor", fd, progressLabel(form));
    S = j; recent = null; busy = false;
    if (again && S.project.vendors.length < MAX_SELLERS) { openDialog(sellerForm()).querySelector("[name=another]").checked = true; }
    else closeDialog();
    tab = "upload"; render();
    toast(j.warning ? "⚠ " + j.warning : isProj ? "Project created. Now add the sellers." : `Added ${S.project.vendors[S.project.vendors.length - 1].name}.`, !!j.warning);
  } catch (e) {
    busy = false; btn.disabled = false; form.querySelector(".upbar").hidden = true;
    toast(e.message, true);
  }
}

async function submitPrice(form) {
  if (busy || !linksValid(form)) return;
  const vid = form.dataset.vid, v = S.project.vendors.find((x) => x.vendor_id === vid);
  const cur = !v.bid ? "none" : v.bid === v.submittal ? "same" : "file";
  const mode = new FormData(form).get("price");
  const fresh = hasInput(form, "bid");
  if (mode === cur && !fresh) { closeDialog(); return; }
  if (mode === "file" && !fresh) return missing(form, "bid", "Add the price offer file, or choose another option.");
  const fd = new FormData(form);
  fd.set("vendor_id", vid); fd.set("mode", mode); fd.delete("price");
  if (mode !== "file") { fd.delete("bid"); fd.delete("bid_url"); }
  busy = true; form.querySelector("button[type=submit]").disabled = true;
  try {
    S = await sendForm("/api/upload/vendor_bid", fd, progressLabel(form));
    busy = false; closeDialog(); render(); toast("Price offer updated.");
  } catch (e) {
    busy = false; form.querySelector("button[type=submit]").disabled = false; form.querySelector(".upbar").hidden = true; toast(e.message, true);
  }
}

async function submitPapers(form) {
  if (busy || !linksValid(form)) return;
  const vid = form.dataset.vid, v = S.project.vendors.find((x) => x.vendor_id === vid);
  const mode = new FormData(form).get("papers"), fresh = hasInput(form, "prequal");
  if (mode === papersOf(v) && !fresh) { closeDialog(); return; }
  if (mode === "file" && !fresh) return missing(form, "prequal", "Add the company papers file, or choose another option.");
  const fd = new FormData(form);
  fd.set("vendor_id", vid); fd.set("mode", mode); fd.delete("papers");
  if (mode !== "file") { fd.delete("prequal"); fd.delete("prequal_url"); }
  busy = true; form.querySelector("button[type=submit]").disabled = true;
  try {
    S = await sendForm("/api/upload/vendor_prequal", fd, progressLabel(form));
    busy = false; closeDialog(); render(); toast("Company papers updated.");
  } catch (e) {
    busy = false; form.querySelector("button[type=submit]").disabled = false; form.querySelector(".upbar").hidden = true; toast(e.message, true);
  }
}

/* Several files dropped on "+": one seller per file, named from each document's title. */
async function bulkAdd(files) {
  if (busy) return;
  const okType = files.filter((f) => /\.(pdf|md|txt)$/i.test(f.name) && f.size > 0 && f.size <= MAX_MB * 1048576);
  const room = MAX_SELLERS - S.project.vendors.length, list = okType.slice(0, room);
  if (!list.length) { toast(room ? `Use PDF, Markdown or text files up to ${MAX_MB} MB.` : `This project already has ${MAX_SELLERS} sellers.`); return; }
  busy = true; render();
  const prog = $("#progress"); prog.hidden = false;
  const failed = [], warned = [];
  for (let i = 0; i < list.length; i++) {
    prog.innerHTML = `<span class="pstep running"><span class="spinner"></span> Adding ${esc(list[i].name)} · ${i + 1} of ${list.length}</span>`;
    const fd = new FormData(); fd.set("name", ""); fd.set("submittal", list[i]);
    try { S = await sendForm("/api/upload/vendor", fd, () => {}); if (S.warning) warned.push(list[i].name); render(); }
    catch (e) { failed.push(`${list[i].name}: ${e.message}`); }
  }
  busy = false; recent = null; render();
  const added = list.length - failed.length;
  prog.innerHTML = `<span class="pstep ${failed.length ? "failed" : "done"}">${failed.length ? "✕" : "✓"} Added ${added} of ${list.length}</span><span class="grow"></span>${progClose()}`;
  setTimeout(() => { prog.hidden = true; }, 5000);
  toast([added ? `Added ${added} seller${added === 1 ? "" : "s"}, named from each document. Set each price offer on its card.` : "",
    failed.length ? `Not added: ${failed.join("; ")}.` : "",
    okType.length > list.length ? `${okType.length - list.length} file(s) left out: ${MAX_SELLERS} sellers at most.` : "",
    files.length > okType.length ? `${files.length - okType.length} file(s) skipped: not PDF, Markdown or text, or too big.` : ""].filter(Boolean).join(" "), true);
}

async function saveRename(form) {
  const vid = form.dataset.vid, name = form.n.value.trim();
  const v = S.project.vendors.find((x) => x.vendor_id === vid);
  renaming = null;
  if (!v || !name || name === v.name) { render(); return; }
  try { const j = await call("POST", "/api/upload/rename_vendor", { vendor_id: vid, name }); S = j; toast(j.warning ? "⚠ " + j.warning : "Renamed.", !!j.warning); }
  catch (e) { toast(e.message); }
  render();
}
function startRename(vid) {
  renaming = vid; render();
  const i = $(".rename input"); if (i) { i.focus(); i.select(); }
}
async function setEligibility(on) {
  try { S = await call("POST", "/api/upload/options", { check_eligibility: on }); toast(on ? "Bidder eligibility will be checked in the next run." : "Eligibility checks are off for the next run."); }
  catch (e) { toast(e.message); }
  render();
}

/* events for the Documents screen */
document.addEventListener("click", (e) => {
  const t = e.target.closest("[data-dzmode],[data-dzclear],[data-do]");
  if (!t) return;
  if (t.hasAttribute("data-dzmode")) { const z = t.closest(".dzf"); dzMode(z, !t.dataset.on); return; }
  if (t.hasAttribute("data-dzclear")) { const z = t.closest(".dzf"); z.querySelector("input[type=file]").value = ""; dzShow(z, null); return; }
  const v = t.dataset.vid && S.project.vendors.find((x) => x.vendor_id === t.dataset.vid);
  switch (t.dataset.do) {
    case "dlgclose": if (!busy) closeDialog(); break;
    case "addseller": openDialog(sellerForm()); break;
    case "newproject": leaveRun().then((ok) => ok && openDialog(projectForm(true))); break;
    case "price": if (v) openDialog(priceForm(v)); break;
    case "papers": if (v) openDialog(papersForm(v)); break;
    case "revision": if (v) openDialog(revisionForm(v)); break;
    case "revremove": if (v && confirm("Remove this seller’s resubmittal?")) submitRevision(t.closest("form"), true); break;
    case "revcompare": case "revcheck": case "revadopt": if (v) revisionAction(t.dataset.do, v); break;
    case "runprequal": runPrequal(); break;
    case "usetitle":
      if (v) call("POST", "/api/upload/rename_vendor", { vendor_id: v.vendor_id, name: v.doc_title })
        .then((j) => { S = j; render(); toast("Renamed to the document’s name."); }).catch((err) => toast(err.message));
      break;
    case "runall": runLive(true); break;
    case "stoprun": stopRun(); break;
    case "closeprog": $("#progress").hidden = true; break;
  }
});
document.addEventListener("change", (e) => {
  const i = e.target;
  if (i.matches(".dz input[type=file]")) dzShow(i.closest(".dzf"), dzCheck(i));
  else if (i.id === "bulkIn") { const fs = [...i.files]; i.value = ""; fs.length === 1 ? openSellerWith(fs[0]) : bulkAdd(fs); }
  else if (i.name === "price" && i.form) i.form.querySelector("[data-price-file]").hidden = i.value !== "file";
  else if (i.name === "papers" && i.form) i.form.querySelector("[data-papers-file]").hidden = i.value !== "file";
  else if (i.id === "eligToggle") setEligibility(i.checked);
});
document.addEventListener("keydown", (e) => {
  if (e.target.matches(".rename input") && e.key === "Escape") { e.preventDefault(); renaming = null; render(); }
});
document.addEventListener("focusout", (e) => {
  if (!e.target.matches(".rename input")) return;
  const f = e.target.form;
  setTimeout(() => { if (renaming === f.dataset.vid && document.contains(f)) saveRename(f); }, 150);
});
function openSellerWith(file) {
  const d = openDialog(sellerForm());
  const inp = d.querySelector('input[name="submittal"]');
  const dt = new DataTransfer(); dt.items.add(file); inp.files = dt.files;
  dzShow(inp.closest(".dzf"), dzCheck(inp));
}
/* drag and drop: onto a drop zone, or onto "+" to add sellers; anywhere else does nothing (no accidental navigation) */
const dragsFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
document.addEventListener("dragover", (e) => {
  if (!dragsFiles(e)) return;
  e.preventDefault();
  const z = e.target.closest(".dz:not([hidden]), .add-tile:not(.full):not(:disabled)");
  document.querySelectorAll(".over").forEach((x) => { if (x !== z) x.classList.remove("over"); });
  if (z) z.classList.add("over");
  e.dataTransfer.dropEffect = z ? "copy" : "none";
});
document.addEventListener("dragleave", (e) => {
  const z = e.target.closest(".over");
  if (z && !z.contains(e.relatedTarget)) z.classList.remove("over");
});
document.addEventListener("drop", (e) => {
  if (!dragsFiles(e)) return;
  e.preventDefault();
  document.querySelectorAll(".over").forEach((x) => x.classList.remove("over"));
  const z = e.target.closest(".dz:not([hidden]), .add-tile:not(.full):not(:disabled)");
  const files = [...e.dataTransfer.files];
  if (!z || !files.length || busy) return;
  if (z.classList.contains("add-tile")) { files.length === 1 ? openSellerWith(files[0]) : bulkAdd(files); return; }
  const inp = z.querySelector("input[type=file]");
  const dt = new DataTransfer(); dt.items.add(files[0]); inp.files = dt.files;
  dzShow(z.closest(".dzf"), dzCheck(inp));
  if (files.length > 1) toast("One file per box: the first one was used.");
});

/* ---------- empty ---------- */
function renderUnavailable(what) {
  if (S.source === "demo") {  // a recorded demo without these documents: point to the demo that has them
    const other = (S.demos || []).find((d) => d.id !== S.demo_id);
    const title = { leveling: "Bid leveling", risk: "Delivery risk", prequal: "Pre-qualification" }[tab] || "This check";
    return `<div class="empty unavail"><h1>${title} is not part of ${esc(S.project.name)}</h1>
      <p>${esc(S.project.note || "This demo project")}. Its documents are the spec, each seller’s submittal and bid, so ${title.toLowerCase()} has nothing to read here.</p>
      ${other ? `<div class="btns"><button class="btn primary" data-demo="${esc(other.id)}">Open ${esc(other.name)}</button></div>` : ""}</div>`;
  }
  return `<div class="empty unavail"><h1>${esc(what)}</h1><p>Add the missing documents in the Documents tab, then run again.</p>
    <div class="btns"><button class="btn" data-tab="upload">Go to Documents</button></div></div>`;
}
function renderEmpty() {
  if (S.source === "upload") {
    return `<div class="empty"><h1>${esc(S.project.name)}: ready to check</h1>
      <p>${S.project.vendors.length} seller(s) uploaded. Run the specialists to check each submittal against your spec${S.can.leveling ? ", level the bids" : ""}${S.can.risk ? " and test delivery risk" : ""}.</p>
      <div class="btns"><button class="btn" data-tab="upload">Documents</button>
      <button class="btn primary" data-act="live" ${S.has_key && S.can.compliance ? "" : "disabled"}>Run live</button></div></div>`;
  }
  return `<div class="empty">
    <h1>Award the switchboard package, with every number traced to a document</h1>
    <p>Three bids, three submittals, three sets of company papers, one schedule. Procura's specialists check each
    submittal against the spec, level the bids on a common scope, check each seller can be awarded at all, and test
    whether the award arrives in time. Click any finding to see the exact
    page it came from.</p>
    <div class="btns">
      <button class="btn" data-act="replay">Load recorded run</button>
      <button class="btn primary" data-act="live" ${S.has_key ? "" : "disabled"}>Run live</button>
      <button class="btn" data-tab="upload">Use your own documents</button>
    </div>
    <div class="flow"><span class="box">Spec + submittals</span>→<span class="box">① Compliance</span>→<span class="box">② Bid leveling</span>→<span class="box">③ Pre-qualification</span>→<span class="box">④ Lead time + delivery risk</span>→<span class="box">Award decision for a person</span></div>
  </div>`;
}

/* ---------- 1. compliance ---------- */
function natKey(sec) { return sec.split(".").map((x) => (isNaN(x) ? x : x.padStart(3, "0"))).join("."); }

const OPS = { ">=": "at least", "<=": "at most", "==": "exactly", present: "must be provided", text: "described as", in: "one of" };
const isBuyer = (r) => r.origin === "buyer";
function reqOrder(a, b) {
  if (isBuyer(a) !== isBuyer(b)) return isBuyer(a) ? 1 : -1;
  if (isBuyer(a)) return parseInt(a.req_id.slice(2)) - parseInt(b.req_id.slice(2));
  return natKey(a.req_id).localeCompare(natKey(b.req_id));
}

function renderBuyerPanel(vids) {
  const list = S.buyer_requirements || [];
  const pend = S.pending_buyer || {};
  const pendingN = new Set(Object.values(pend).flat()).size;   // distinct requirements still to check
  const items = list.map((r) => `<li><span class="by">${esc(r.req_id)}</span>
      <div class="br-text"><b>${esc(r.attribute)}</b> <span class="meta">${esc(OPS[r.operator] || r.operator)} ${esc(r.value || "")}</span>
      ${r.critical ? '<span class="crit">CRITICAL</span>' : ""}<div class="req-text">${esc(r.text)}</div></div>
      <button class="icon-btn" data-rmreq="${esc(r.req_id)}" title="Remove this requirement" aria-label="Remove ${esc(r.req_id)}">✕</button></li>`).join("");
  const runBtn = pendingN && vids.length ? `<button class="btn primary" data-act="buyercheck" ${busy || !S.has_key ? "disabled" : ""}
      title="${S.has_key ? "" : "Needs the API key"}">Check ${pendingN} new requirement${pendingN === 1 ? "" : "s"} for ${Object.keys(pend).length} seller${Object.keys(pend).length === 1 ? "" : "s"}</button>` : "";
  return `<details class="card buyer" ${list.length || buyerOpen ? "open" : ""}>
    <summary><div><b>Your own requirements</b> <span class="meta">${list.length ? `${list.length} added` : "check things the spec doesn’t mention"}</span></div>${runBtn}</summary>
    <p class="meta" style="margin:10px 0 12px">Added by the buyer, checked for every seller with the same proof. They are marked <span class="by">B-1</span>, not given a spec page.
      Only new items are checked, so existing results are kept.</p>
    ${items ? `<ul class="br-list">${items}</ul>` : ""}
    <form id="fReq" class="br-form">
      <input name="attribute" maxlength="80" placeholder="What (e.g. Warranty)" aria-label="What is required">
      <select name="operator" aria-label="Comparison">
        <option value=">=">at least</option><option value="<=">at most</option><option value="==">exactly</option>
        <option value="present">must be provided</option><option value="text">described as</option></select>
      <input name="value" maxlength="60" placeholder="Value (e.g. 5 years)" aria-label="Value with unit">
      <input name="text" class="wide" maxlength="400" required placeholder="Requirement in words (e.g. Warranty of at least 5 years from completion)" aria-label="Requirement in words">
      <label class="chk"><input type="checkbox" name="critical"> Must-have (failing it rules a seller out)</label>
      <button class="btn" type="submit">Add requirement</button>
    </form>
  </details>`;
}

/* ---------- resubmittals: revision B against the current submittal ---------- */
const CHANGE = { regressed: ["critical", "▼", "Got worse"], resolved: ["good", "▲", "Resolved"], changed: ["warning", "↔", "Status changed"],
  value_changed: ["neutral", "≠", "Value changed"], new: ["neutral", "+", "New"], dropped: ["neutral", "–", "Dropped"], unchanged: ["neutral", "=", "Unchanged"] };
const changePill = (k) => { const [t, i, l] = CHANGE[k] || ["neutral", "•", k]; return `<span class="pill s-${t}"><span class="dot"></span><span class="ic" aria-hidden="true">${i}</span>${l}</span>`; };
async function revisionAction(what, v) {
  if (busy || runCtl) return;
  if (what === "revcheck" && !confirm(`Check ${v.name}’s resubmittal against the same requirements?\n\nOne model call, about the cost of one compliance check. Then each requirement is compared with the current submittal.`)) return;
  if (what === "revadopt" && !confirm(`Use the resubmittal as ${v.name}’s submittal?\n\nIts check replaces the current one. Sign-offs on requirements that did not change carry over; the rest need a new look.${S.leveling ? " Bid leveling will need to run again." : ""}`)) return;
  busy = true; render();
  try {
    S = await call("POST", { revcompare: "/api/revision/compare", revcheck: "/api/revision/check", revadopt: "/api/revision/adopt" }[what], { vendor_id: v.vendor_id });
    toast({ revcompare: "Compared.", revcheck: "Resubmittal checked and compared.", revadopt: "The resubmittal is now this seller’s submittal." }[what]);
  } catch (e) { toast(e.message, true); }
  busy = false; render();
}
function renderRevisions() {
  const vs = S.project.vendors.filter((v) => v.revision || S.revisions?.[v.vendor_id]);
  if (!vs.length) return "";
  const line = (x) => `<span class="rvl-text">${esc(x.text)}</span>${srcChip({ doc_id: x.doc_id, page: x.page })}`;
  const one = (v) => {
    const r = S.revisions?.[v.vendor_id]?.result, cmp = S.revisions?.[v.vendor_id];
    const canCheck = S.has_key && S.compliance[v.vendor_id] && !S.locked;
    const btns = `<div class="btns-row">
      <button class="btn small" data-do="revcompare" data-vid="${esc(v.vendor_id)}" ${busy || !v.revision ? "disabled" : ""} title="Line-by-line, with possible substitutions. No model call.">Compare documents</button>
      <button class="btn small primary" data-do="revcheck" data-vid="${esc(v.vendor_id)}" ${busy || !canCheck || !v.revision ? "disabled" : ""} title="${canCheck ? "One model call: check the resubmittal against the same requirements" : !S.compliance[v.vendor_id] ? "Check the current submittal first" : "Needs a model on this server"}">Check the resubmittal</button>
      ${cmp?.checked ? `<button class="btn small" data-do="revadopt" data-vid="${esc(v.vendor_id)}" ${busy ? "disabled" : ""}>Use the resubmittal</button>` : ""}</div>`;
    if (!r) return `<div class="card rv-card"><div class="rv-head"><div><h3>${esc(v.name)}</h3><div class="meta">Resubmittal ${srcChip({ doc_id: stemOf(v.revision) })} against ${srcChip({ doc_id: stemOf(v.submittal) })}</div></div>${btns}</div></div>`;
    const d = r.documents, subs = d?.substitutions || [];
    const items = (r.items || []).filter((i) => i.change !== "unchanged");
    const reqRows = items.map((i) => `<tr><td class="sec">${esc(i.section || "")}</td><td>${esc(i.attribute || i.req_id)}${i.critical ? ' <span class="crit">CRITICAL</span>' : ""}
        ${i.evidence_removed ? `<div class="rv-gone">Evidence from the last revision is gone: “${esc(i.evidence_removed[0].quote)}”</div>` : ""}</td>
      <td>${changePill(i.change)}</td><td>${i.old_status ? pill(i.old_status) : "–"}<div class="meta">${esc(i.old_value || "")}</div></td>
      <td>${i.new_status ? pill(i.new_status) : "–"}<div class="meta">${esc(i.new_value || "")}</div></td></tr>`).join("");
    return `<div class="card rv-card"><div class="rv-head"><div><h3>${esc(v.name)}</h3><div class="meta">Resubmittal ${srcChip({ doc_id: r.new_doc_id })} against ${srcChip({ doc_id: r.old_doc_id })}</div></div>${btns}</div>
      ${r.summary ? `<p class="rv-summary">${esc(r.summary)}</p>` : ""}
      ${r.new_recommendation ? `<div class="kv">Recommendation <span>${pill(r.old_recommendation)}</span> → <span>${pill(r.new_recommendation)}</span></div>` : ""}
      ${subs.length ? `<div class="human"><b>Possible substitution${subs.length > 1 ? "s" : ""}: a person decides</b><ul>${subs.map((x) => `<li>${esc(x.substitution)}<div class="rv-pair"><div class="was">${line(x.old)}</div><div class="now">${line(x.new)}</div></div></li>`).join("")}</ul></div>` : ""}
      ${reqRows ? `<div class="sub-h">Requirements that changed</div><div class="table-scroll"><table class="matrix rv-table"><thead><tr><th>¶</th><th>Requirement</th><th>Change</th><th>Before</th><th>Now</th></tr></thead><tbody>${reqRows}</tbody></table></div>` : ""}
      ${r.review_again?.length ? `<div class="sub-h">Sign-offs to look at again</div><ul class="items">${r.review_again.map((a) => `<li><b>${esc(a.item)}</b> · ${esc(a.reviewer)} had set ${esc(stLabel(a.was))}; ${esc(a.why)}</li>`).join("")}</ul>` : ""}
      ${r.carried_decisions?.length ? `<p class="meta">${r.carried_decisions.length} sign-off(s) carry over unchanged when you use the resubmittal.</p>` : ""}
      ${d ? `<details class="more"><summary>What changed in the document <span class="meta">${d.counts.changed} changed · ${d.counts.added} added · ${d.counts.removed} removed</span></summary>
        ${d.changed.map((c) => `<div class="rv-pair"><div class="was">${line(c.old)}</div><div class="now">${line(c.new)}</div></div>`).join("")}
        ${d.added.map((a) => `<div class="rv-pair"><div class="now">${line(a)}</div></div>`).join("")}
        ${d.removed.map((a) => `<div class="rv-pair"><div class="was">${line(a)}</div></div>`).join("")}</details>` : ""}
      ${!cmp.checked ? `<p class="meta">This compares the documents only. <b>Check the resubmittal</b> to see what each change does to every requirement.</p>` : ""}
    </div>`;
  };
  return `<div class="section-title">Resubmittals <span class="meta">· revision B against the current submittal</span></div>${vs.map(one).join("")}`;
}

/* ---------- named reviewer decisions (compliance and pre-qualification) ---------- */
const FINAL = { compliance: ["complies", "deviates", "missing"], prequal: ["meets", "fails", "missing", "expires_early"] };
const rvRun = (kind, vid) => ((S.reviews || {})[kind] || {})[vid];
const rvItem = (kind, vid, item) => (rvRun(kind, vid)?.items || []).find((x) => x.item === item);
const ACTION = { accept: "Accepted the model’s status", override: "Set by a person" };
const stLabel = (k) => (STATUS[k] || [0, 0, k])[2];
function reviewMark(kind, vid, item) {
  const it = rvItem(kind, vid, item);
  if (!it) return "";
  if (it.decision) return `<span class="rv-mark" title="${esc(ACTION[it.decision.action])} (${esc(stLabel(it.decision.status))}): ${esc(it.decision.reviewer)}">✎ ${esc(it.decision.reviewer.split(" ")[0])}</span>`;
  return it.needs_human ? '<span class="rv-mark open" title="Waiting for a person">open</span>' : "";
}
function reviewSummary(kind, vid) {
  const r = rvRun(kind, vid);
  if (!r) return "";
  const n = r.items.filter((i) => i.needs_human).length;
  return `<div class="rv-sum"><span>${r.open.length ? `<b>${r.open.length}</b> of ${n} hand-offs still open` : `<b class="ok">All ${n} hand-offs decided</b>`}${r.decided ? ` · ${r.decided} decided by ${esc(r.reviewers.join(", "))}` : ""}${r.final_recommendation && !r.open.length ? ` · final: ${esc(stLabel(r.final_recommendation))}` : ""}</span>
    <a class="btn small" href="/api/export?kind=${kind}&vendor_id=${encodeURIComponent(vid)}" download title="Findings, evidence and every decision, as an Excel workbook">Excel</a></div>`;
}
function reviewBlock(kind, vid, item, status) {
  const it = rvItem(kind, vid, item);
  if (!it) return "";
  const d = it.decision;
  const done = d ? `<div class="rv-done"><b>${esc(ACTION[d.action])}</b> · ${pill(d.status)}<div class="meta">${esc(d.reviewer)} · ${esc(new Date(d.at).toLocaleString())}</div>${d.reason ? `<p>${esc(d.reason)}</p>` : ""}</div>` : "";
  const who = esc(localStorage.getItem("procura_reviewer") || "");
  const opts = FINAL[kind].map((k) => `<option value="${k}" ${it.final_status === k ? "selected" : ""}>${esc(stLabel(k))}</option>`).join("");
  return `<div class="field-label">Reviewer’s decision ${it.needs_human && !d ? '<span class="appr">NEEDS SIGN-OFF</span>' : ""}</div>${done}
    <form id="fReview" class="rv-form" data-kind="${kind}" data-vid="${esc(vid)}" data-item="${esc(item)}">
      <label class="field"><span class="flabel">Your name</span><input name="reviewer" value="${who}" maxlength="80" required autocomplete="name"></label>
      ${status !== "needs_review" ? `<div><button class="btn small" name="action" value="accept">Accept: ${esc(stLabel(status))}</button></div>` : ""}
      <div class="rv-over"><label class="field"><span class="flabel">${status === "needs_review" ? "Final status" : "Or set the status"}</span><select name="status">${opts}</select></label>
      <label class="field grow"><span class="flabel">Reason (required when you set the status)</span><input name="reason" maxlength="2000" placeholder="e.g. Catalogue page 4 confirms brushless PMG"></label>
      <button class="btn small primary" name="action" value="override">Set status</button></div>
      <p class="meta">Saved with your name and the time. A later decision on this item replaces this one; both stay in the log. The model’s own result is never changed.</p>
    </form>`;
}
async function submitReview(form, action) {
  const fd = new FormData(form), reviewer = (fd.get("reviewer") || "").trim();
  if (reviewer) localStorage.setItem("procura_reviewer", reviewer);
  const { kind, vid, item } = form.dataset;
  try {
    S = await call("POST", "/api/review", { kind, vendor_id: vid, item, reviewer, action, status: action === "override" ? fd.get("status") : null, reason: fd.get("reason") || "" });
    render();
    if (kind === "compliance") showFinding(vid, item); else showPrequal(vid, item);
    toast("Decision saved.");
  } catch (e) { toast(e.message); }
}

function renderCompliance() {
  const vids = S.project.vendors.map((v) => v.vendor_id).filter((v) => S.compliance[v]);
  if (!vids.length) return renderEmpty();
  const reqs = new Map();
  const cell = {};
  for (const vid of vids) {
    for (const f of S.compliance[vid].result.findings) {
      const r = f.requirement;
      const have = reqs.get(r.req_id);
      if (!have || (!have.text_en && r.text_en)) reqs.set(r.req_id, r);   // prefer the copy that carries translations
      cell[vid + "|" + r.req_id] = f;
    }
  }
  for (const r of S.buyer_requirements || []) if (!reqs.has(r.req_id)) reqs.set(r.req_id, r);
  const all = [...reqs.values()].sort(reqOrder);
  let rows = all;
  if (filter === "problems") rows = rows.filter((r) => vids.some((v) => { const s = (cell[v + "|" + r.req_id] || {}).status; return s && s !== "complies"; }));
  if (filter === "critical") rows = rows.filter((r) => r.critical && vids.some((v) => ["deviates", "missing"].includes((cell[v + "|" + r.req_id] || {}).status)));
  if (filter === "buyer") rows = rows.filter(isBuyer);
  if (filter === "eligibility") rows = rows.filter((r) => r.group === "eligibility");
  const ne = all.filter((r) => r.group === "eligibility").length;

  // headline numbers for the whole package
  const crit = vids.reduce((a, v) => a + S.compliance[v].result.critical_deviations.length, 0);
  const handoff = vids.reduce((a, v) => a + S.compliance[v].result.findings.filter((f) => f.needs_human).length, 0);
  const avg = vids.reduce((a, v) => a + S.compliance[v].confidence, 0) / vids.length;
  const nb = all.filter(isBuyer).length;
  const kpis = `<div class="kpis">
    <div class="kpi"><span class="k">Sellers checked</span><b>${vids.length}</b><span class="s">of ${S.project.vendors.length} uploaded</span></div>
    <div class="kpi"><span class="k">Requirements</span><b>${all.length - nb}</b><span class="s">from the spec${nb ? ` + ${nb} added by the buyer` : ""}</span></div>
    <div class="kpi bad"><span class="k">Critical problems</span><b>${crit}</b><span class="s">across all sellers</span></div>
    <div class="kpi"><span class="k">For a person to decide</span><b>${handoff}</b><span class="s">avg. confidence ${pct(avg)}</span></div>
  </div>`;

  const cards = vids.map((vid) => {
    const env = S.compliance[vid], res = env.result, sm = res.summary;
    const total = Object.values(sm).reduce((a, x) => a + x, 0) || 1;
    const seg = (k) => sm[k] ? `<i class="s-${STATUS[k][0]}" style="flex:${sm[k]}" title="${sm[k]} ${STATUS[k][2].toLowerCase()}"></i>` : "";
    const c = (k, label) => `<div class="count"><b class="tabnum">${sm[k] ?? 0}</b><span><i class="dot" style="background:var(--${STATUS[k][0]})"></i>${label}</span></div>`;
    return `<div class="card vcard">
      <div class="vc-top"><div><h3>${esc(vendorName(vid))}</h3><div class="sub">${res.submittal_doc_ids.map(esc).join(", ")}</div></div>${pill(res.recommendation)}</div>
      <div class="stack" role="img" aria-label="${sm.complies || 0} of ${total} requirements met">${seg("complies")}${seg("needs_review")}${seg("missing")}${seg("deviates")}</div>
      <div class="counts">${c("complies", "meets")}${c("deviates", "fails")}${c("missing", "missing")}${c("needs_review", "review")}</div>
      <div class="conf">Confidence <span class="bar"><i style="width:${env.confidence * 100}%"></i></span> <b class="tabnum">${pct(env.confidence)}</b></div>
      <div class="meta" style="margin-top:8px">${res.critical_deviations.length} critical · ${env.meta.llm_calls} model call(s) · $${env.meta.cost_usd.toFixed(2)} · ${Math.round(env.meta.latency_s)} s</div>
      ${reviewSummary("compliance", vid)}
    </div>`;
  }).join("");

  const head = vids.map((v) => `<th>${esc(vendorName(v))}</th>`).join("");
  const body = rows.map((r) => {
    const cells = vids.map((vid) => {
      const f = cell[vid + "|" + r.req_id];
      if (!f) return `<td>${isBuyer(r) ? '<span class="pill s-neutral"><span class="dot"></span>Not checked yet</span>' : '<span class="meta">–</span>'}</td>`;
      return `<td>${pill(f.status, "", `data-finding="${esc(vid)}|${esc(r.req_id)}" title="Click for evidence"`)}${reviewMark("compliance", vid, r.req_id)}</td>`;
    }).join("");
    return `<tr class="${isBuyer(r) ? "row-buyer" : ""}"><td class="sec">${isBuyer(r) ? `<span class="by">${esc(r.req_id)}</span>` : esc(r.section)}</td>
      <td class="req"><div class="req-attr">${esc(attrOf(r))}${r.critical ? '<span class="crit" title="Safety, rating, code listing, fit or seismic">CRITICAL</span>' : ""}${isBuyer(r) ? '<span class="tag-buyer">Added by the buyer</span>' : ""}${r.group === "eligibility" ? '<span class="tag-elig">Eligibility</span>' : ""}${r.allows_equivalent ? '<span class="tag-eq" title="The spec allows an equivalent product">≈ or equivalent</span>' : ""}</div>
      <div class="req-text">${esc(r.text)}</div>${!local() && r.text_en ? `<div class="req-en">EN · ${esc(r.text_en)}</div>` : ""}</td>${cells}</tr>`;
  }).join("");

  const chip = (k, label) => `<button class="chip ${filter === k ? "on" : ""}" data-filter="${k}">${label}</button>`;
  return `${kpis}
    <div class="grid3">${cards}</div>
    ${renderRevisions()}
    ${renderBuyerPanel(vids)}
    <div class="filters">${chip("all", `All (${all.length})`)}${chip("problems", "Any seller has an issue")}${chip("critical", "Critical problems")}${nb ? chip("buyer", `Added by the buyer (${nb})`) : ""}${ne ? chip("eligibility", `Eligibility (${ne})`) : ""}</div>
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
  const tr = r.text_en ? `<p class="translation"><span>English translation</span>${esc(r.text_en)}<em>The original quote above is the proof; this translation is for reading.</em></p>` : "";
  const other = f.explanation_local ? (local()
    ? `<details class="alt-lang"><summary class="meta">In English</summary><p>${esc(f.explanation)}</p></details>`
    : `<details class="alt-lang"><summary class="meta">${esc(LANG_NAME[docLang()] || docLang() || "Original language")}</summary><p>${esc(f.explanation_local)}</p></details>`) : "";
  openDrawer(`${r.section} · ${attrOf(r)}`, `
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">${pill(f.status)} <span class="meta">${esc(vendorName(vid))}</span>${r.critical ? '<span class="crit">CRITICAL</span>' : ""}</div>
    ${f.needs_human ? `<div class="human"><b>Needs a person.</b> Confidence ${pct(f.confidence)} is below the hand-off threshold, or a critical item could not be settled.</div>` : ""}
    ${isBuyer(r)
      ? `<div class="field-label">Buyer requires <span class="val">${esc(OPS[r.operator] || r.operator)} ${esc(r.value ?? "")}</span></div>
         <div class="quote buyer-q"><div class="q">“${esc(r.text)}”</div><div class="where"><span class="tag-buyer">Added by the buyer${r.added_at ? " · " + esc(r.added_at) : ""}</span><span class="meta">not from the spec document</span></div></div>`
      : `<div class="field-label">Spec requires <span class="val">${esc(OPS[r.operator] || r.operator)} ${esc(r.value ?? "")}</span></div>
         <div class="quote"><div class="q">“${esc(r.text)}”</div><div class="where"><span><span class="verified">✓ verified</span> · ${esc(r.source.doc_id)} p.${esc(r.source.page)}</span>${srcChip(r.source)}</div></div>${tr}`}
    <div class="field-label">Submittal says ${f.submitted_value ? `<span class="val">${esc(f.submitted_value)}</span>` : ""}</div>${ev}
    <div class="field-label">Why</div><p>${esc(explOf(f))}</p>${other}
    <div class="field-label">Confidence</div>
    <div class="conf"><span class="bar"><i style="width:${f.confidence * 100}%"></i></span><b class="tabnum">${pct(f.confidence)}</b></div>
    <p class="meta">Evidence level <b>${esc(f.evidence_level)}</b>: ${esc(LEVEL[f.evidence_level] || "")} Confidence is set by code from the evidence, never by the model.</p>
    ${reviewBlock("compliance", vid, reqId, f.status)}`);
}

/* ---------- 2. leveling ---------- */
function renderLeveling() {
  if (!S.leveling) return renderEmpty();
  const L = S.leveling, R = L.result;
  const stale = S.leveling_stale ? `<div class="card notice"><div><b>Compliance results changed since these bids were leveled.</b>
      <div class="meta">A buyer-added requirement can change who is eligible. Re-run bid leveling to update the award.</div></div>
      <button class="btn primary" data-act="relevel" ${busy || !S.has_key ? "disabled" : ""}>Re-run bid leveling</button></div>` : "";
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
      ${S.prequal[v.vendor_id] ? `<div class="pq-line"><span class="meta">Pre-qualification</span>${pill(S.prequal[v.vendor_id].result.decision, "", 'data-tab="prequal"')}</div>` : ""}
      ${gaps}
      <div class="sub-h">Adjustments to a common scope</div><ul class="items">${adj}</ul>
      <div class="sub-h">Commercial and technical risks</div><ul class="items">${risks}</ul>
      <div class="sub-h">Scope checklist</div><div class="scope">${scope}</div>
    </div>`;
  }).join("");

  return `${stale}${head}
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

/* ---------- 3. pre-qualification ---------- */
const PQ_CAT = { licensing: "Licence", insurance: "Insurance", bonding: "Bonding", safety: "Safety", financial: "Financial", experience: "Experience", legal: "Legal" };
function pqValue(c, v) {
  if (v == null || v === "") return "–";
  if (String(v).includes(" vs ")) return String(v).split(" vs ").map((x) => pqValue(c, x)).join(" vs ");
  if (c.kind === "money") { const n = parseFloat(String(v).replace(/[^0-9.]/g, "")); return isNaN(n) ? v : "$" + Math.round(n).toLocaleString("en-US"); }
  if (c.kind === "date" && /^\d{4}-\d{2}-\d{2}$/.test(v)) return fmtDate(v);
  return v;
}
function pqRequired(f, generic = false) {
  const c = f.criterion, r = generic && c.value && c.value.includes("{bid_total}") ? null : f.required_value;
  if (c.kind === "date") return r ? "in force through " + pqValue(c, r) : "in force";
  if (c.kind === "present") return "must be provided";
  if (c.kind === "text") return "judged";
  if (c.value && c.value.includes("{bid_total}")) return r ? `${OPS[c.operator]} ${pqValue(c, r)} (the seller’s leveled bid)` : "at least the seller’s leveled bid";
  return `${OPS[c.operator] || c.operator} ${pqValue(c, r)}`;
}
const pqAsk = (x, vendor) => { const t = x.startsWith(vendor + ": ") ? x.slice(vendor.length + 2) : x; return t.charAt(0).toUpperCase() + t.slice(1); };
function prequalVendors() { return S.project.vendors.filter((v) => S.prequal[v.vendor_id]?.result?.findings); }
function renderPrequal() {
  const done = prequalVendors();
  const todo = S.project.vendors.filter((v) => v.prequal && !S.prequal[v.vendor_id]);
  const runCard = todo.length ? `<div class="card notice"><div><b>${done.length ? `${todo.length} seller${todo.length === 1 ? "" : "s"} not pre-qualified yet` : "Pre-qualification has not run for this project yet"}</b>
      <div class="meta">${S.mode === "replay" && !done.length ? "The recorded run does not include this specialist yet. " : ""}One model call per seller, about $0.06 each.${S.leveling ? " Bonding is checked against each seller’s leveled bid." : " Run bid leveling first to check bonding against each bid."}${!S.has_key ? " No API key on this server: start it with run_ui.ps1 to enter one." : ""}</div></div>
      <button class="btn primary" data-do="runprequal" ${busy || runCtl || !S.has_key ? "disabled" : ""}>Run pre-qualification</button></div>` : "";
  if (!done.length) return runCard || renderUnavailable("Pre-qualification needs each seller’s company papers");

  const lev = S.leveling?.result, recId = lev?.recommended_vendor_id, rec = recId && S.prequal[recId]?.result;
  const head = rec ? `<div class="card headline pq-head">
      <div><div class="label">Recommended award</div><div class="big">${esc(vendorName(recId))}</div></div>
      <div><div class="label">Pre-qualification</div>${pill(rec.decision)}</div>
      <div style="flex-basis:100%"><p class="pq-award">${esc((rec.award_check || "").replaceAll(rec.vendor, vendorName(recId)))}</p>
      ${rec.document_requests.length ? `<div class="sub-h">Before award, ask ${esc(vendorName(recId))} to <span class="appr">NEEDS SIGN-OFF</span></div><ul class="reasons">${rec.document_requests.map((x) => `<li>${esc(pqAsk(x, rec.vendor))}</li>`).join("")}</ul>` : ""}</div></div>` : "";

  const cards = done.map((v) => {
    const r = S.prequal[v.vendor_id].result, n = r.findings.length, ok = r.summary.meets || 0;
    return `<div class="card pq-card">
      <div class="pq-top"><h3>${esc(v.name)}</h3>${pill(r.decision)}</div>
      <div class="pq-meter" title="${ok} of ${n} criteria met"><i style="width:${Math.round(ok / n * 100)}%"></i></div>
      <div class="meta">${ok} of ${n} criteria met${r.bid_total_usd != null ? ` · bonding checked against ${money(r.bid_total_usd)}` : ""}</div>
      <ul class="why-list">${r.decision_reasons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
      ${r.document_requests.length ? `<div class="sub-h">Documents to request <span class="appr">NEEDS SIGN-OFF</span></div><ul class="items">${r.document_requests.map((x) => `<li>${esc(pqAsk(x, r.vendor))}</li>`).join("")}</ul>` : ""}
      ${reviewSummary("prequal", v.vendor_id)}
    </div>`;
  }).join("");

  const crits = done[0] ? S.prequal[done[0].vendor_id].result.findings.map((f) => f.criterion) : [];
  const rows = crits.map((c) => {
    const first = S.prequal[done[0].vendor_id].result.findings.find((f) => f.criterion.crit_id === c.crit_id);
    const cells = done.map((v) => {
      const f = S.prequal[v.vendor_id].result.findings.find((x) => x.criterion.crit_id === c.crit_id);
      if (!f) return "<td>–</td>";
      return `<td>${pill(f.status, "", `data-pq="${esc(v.vendor_id)}|${esc(c.crit_id)}" title="Click for the proof"`)}${reviewMark("prequal", v.vendor_id, c.crit_id)}${f.stated_value ? `<div class="pq-val">${esc(pqValue(c, f.stated_value))}</div>` : ""}</td>`;
    }).join("");
    return `<tr><th scope="row"><div class="pq-crit">${esc(c.text)}${c.critical ? ' <span class="req-k">required</span>' : ""}</div>
      <div class="meta"><span class="tag muted">${esc(PQ_CAT[c.category] || c.category)}</span> ${esc(pqRequired(first, true))}</div></th>${cells}</tr>`;
  }).join("");
  return `${runCard}${head}
    <div class="section-title">Who can be awarded</div><div class="grid3">${cards}</div>
    <div class="section-title">Every criterion, every seller <span class="meta">· click a status for the quote it rests on</span></div>
    <div class="card pq-table-card"><table class="pq-table"><thead><tr><th>Criterion</th>${done.map((v) => `<th>${esc(v.name)}</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table></div>`;
}
function showPrequal(vid, cid) {
  const r = S.prequal[vid].result, f = r.findings.find((x) => x.criterion.crit_id === cid), c = f.criterion;
  const ev = f.evidence.map((s) => `<li><blockquote class="${s.verified ? "" : "unverified-q"}">“${esc(s.quote)}”</blockquote>${srcChip(s)}</li>`).join("") || '<li class="meta">No statement found in the papers.</li>';
  openDrawer(`${vendorName(vid)} · ${c.text}`, `<div class="kv" style="margin-bottom:10px">${pill(f.status)}
      <span>Required <b>${esc(pqRequired(f))}</b></span><span>Stated <b>${esc(pqValue(c, f.stated_value))}</b></span>
      <span>Confidence <b>${pct(f.confidence)}</b></span><span>Evidence <b>${esc(f.evidence_level)}</b></span></div>
    ${f.needs_human ? '<div class="human"><b>A person decides this one</b></div>' : ""}
    <div class="sub-h">Why</div><p>${esc(f.explanation)}</p>
    <div class="sub-h">What the seller’s papers say</div><ul class="items">${ev}</ul>
    <div class="sub-h">Criterion</div><p class="meta">${esc(c.crit_id)} · ${esc(PQ_CAT[c.category] || c.category)}${c.critical ? " · required for award" : " · not required for award"} ${c.source ? srcChip(c.source) : ""}</p>
    ${reviewBlock("prequal", vid, cid, f.status)}`);
}
async function runPrequal() {
  if (S.locked) { tab = "upload"; render(); toast("Enter the access code to run live checks."); return; }
  const todo = S.project.vendors.filter((v) => v.prequal && !S.prequal[v.vendor_id]);
  if (!todo.length || busy || runCtl) return;
  busy = true; render();
  const prog = $("#progress"); prog.hidden = false;
  try {
    for (let i = 0; i < todo.length; i++) {
      prog.innerHTML = `<span class="pstep running"><span class="spinner"></span> Pre-qualification · ${esc(todo[i].name)} (${i + 1} of ${todo.length})</span>`;
      S = await call("POST", "/api/run/prequal", { vendor_id: todo[i].vendor_id });
      render();
    }
    prog.innerHTML = `<span class="pstep done">✓ Pre-qualified ${todo.length} seller(s)</span><span class="grow"></span>${progClose()}`;
  } catch (e) { toast("Pre-qualification failed: " + e.message); }
  busy = false; render();
  setTimeout(() => { prog.hidden = true; }, 4000);
}

/* ---------- 5. find alternatives: equivalent products and new suppliers ---------- */
const listVal = (a) => (a || []).join(", ");
const DISC_OPS = { ">=": "at least ", "<=": "at most ", "==": "", in: "one of ", text: "", present: "provided" };
const fmtReq = (r) => { const m = /^(>=|<=|==|in|text|present)\s*(.*)$/.exec(r || ""); return m ? (DISC_OPS[m[1]] + m[2]).trim() || "provided" : r; };
function whereSelect(name) {
  const off = S.offline;
  return `<label class="field"><span class="flabel">Where to look</span>
    <select name="where" ${off ? "disabled" : ""}>
      <option value="library">Sample library on this server (offline)</option>
      <option value="web" ${off ? "disabled" : ""}>The web${off ? " (off in private mode)" : ""}</option>
    </select></label>`;
}
function discoverRunNote(what) {
  return !S.has_key ? `<p class="meta">No model on this server: start it with run_ui.ps1 (cloud key) or run_private.ps1 (local model) to run ${what}.</p>` : "";
}
function renderDiscover() {
  const d = S.discovery || {}, P = S.products?.result, V = S.suppliers?.result;
  const dis = busy || runCtl || !S.has_key ? "disabled" : "";
  const pForm = `<form class="card disc-form" id="fProducts">
      <div class="disc-h"><span class="meta">When the chosen product is late or unavailable: other manufacturers’ data sheets, each checked against the spec’s product lines.</span></div>
      <div class="two"><label class="field"><span class="flabel">What is needed</span><input name="item" required maxlength="200" value="${esc(d.item || "")}"></label>
      <label class="field"><span class="flabel">Late or unavailable product <i class="opt">optional</i></span><input name="unavailable" maxlength="200" value="${esc(d.unavailable || "")}"></label></div>
      <div class="two"><label class="field"><span class="flabel">Leave out manufacturers <i class="opt">comma-separated</i></span><input name="exclude" maxlength="400" value="${esc(listVal(d.exclude_makers))}"></label>
      ${whereSelect()}</div>
      ${discoverRunNote("the search")}
      <div class="btns-row"><button class="btn primary" type="submit" ${dis}>Find equivalents</button>
      <span class="meta">About $0.15 per candidate checked, up to 3 candidates.</span></div></form>`;
  const vForm = `<form class="card disc-form" id="fSuppliers">
      <div class="disc-h"><span class="meta">Companies doing the trade, found in public pages. Every name, capability and location is quoted from a page and checked.</span></div>
      <div class="two"><label class="field"><span class="flabel">Trade or product</span><input name="trade" required maxlength="200" value="${esc(d.trade || "")}"></label>
      <label class="field"><span class="flabel">Region <i class="opt">optional</i></span><input name="region" maxlength="120" value="${esc(d.region || "")}"></label></div>
      <div class="two"><label class="field"><span class="flabel">Must have <i class="opt">comma-separated</i></span><input name="must_have" maxlength="400" value="${esc(listVal(d.must_have))}"></label>
      <label class="field"><span class="flabel">Already known <i class="opt">left out</i></span><input name="exclude" maxlength="400" value="${esc(listVal(d.exclude_vendors))}"></label></div>
      <div class="two">${whereSelect()}<span></span></div>
      ${discoverRunNote("the search")}
      <div class="btns-row"><button class="btn primary" type="submit" ${dis}>Find suppliers</button>
      <span class="meta">One model call per batch of pages, about $0.10.</span></div></form>`;
  return `<div class="section-title">Equivalent products</div>${P ? renderProducts(P, S.products) : pForm}
    ${P ? `<details class="card disc-again"><summary>Search again with other terms</summary>${pForm}</details>` : ""}
    <div class="section-title">New suppliers</div>${V ? renderSuppliers(V, S.suppliers) : vForm}
    ${V ? `<details class="card disc-again"><summary>Search again with other terms</summary>${vForm}</details>` : ""}`;
}
function searchedLine(r, env) {
  return `<p class="meta">Searched ${esc(r.searched_in)} for: ${r.queries.map((q) => `<span class="tag muted">${esc(q)}</span>`).join(" ")}
    · ${env.meta.web_searches} search${env.meta.web_searches === 1 ? "" : "es"} · ${env.meta.llm_calls} model calls · $${(env.meta.cost_usd || 0).toFixed(2)} · ${Math.round(env.meta.latency_s)} s</p>`;
}
function renderProducts(r, env) {
  const best = r.candidates[0];
  const head = `<div class="card headline disc-head">
      <div><div class="label">Needed</div><div class="big sm">${esc(r.item)}</div>${r.unavailable ? `<div class="meta">instead of ${esc(r.unavailable)}</div>` : ""}</div>
      <div><div class="label">Best candidate</div>${best ? `<div class="big sm">${esc(best.manufacturer)} ${esc(best.product)}</div>${pill(best.verdict)}` : '<div class="meta">None confirmed</div>'}</div>
      <div style="flex-basis:100%"><div class="sub-h">Next step <span class="appr">NEEDS SIGN-OFF</span></div><p>${esc(r.recommendation)}</p>
      <ul class="why-list">${env.human_review_reasons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
      ${searchedLine(r, env)}</div></div>`;
  const line = (x, ci) => `<li><button class="linkbtn" data-cand="${ci}|${esc(x.req_id)}">${esc(x.attribute)}</button>
      <span class="meta"> · spec ${esc(fmtReq(x.required))}${x.offered ? ` · sheet ${esc(x.offered)}` : ""}${x.critical ? ' · <span class="req-k">required</span>' : ""}</span></li>`;
  const cards = r.candidates.map((c, ci) => `<div class="card pq-card disc-card">
      <div class="pq-top"><h3>${c.rank}. ${esc(c.manufacturer)} <span class="meta">${esc(c.product)}</span></h3>${pill(c.verdict)}</div>
      <div class="pq-meter" title="${c.counts.meets} of ${c.counts.of} product lines met"><i style="width:${Math.round(c.counts.meets / Math.max(1, c.counts.of) * 100)}%"></i></div>
      <div class="meta">${c.counts.meets} of ${c.counts.of} product lines met on the data sheet · ${srcChip(c.identity)}</div>
      ${c.falls_short.length ? `<div class="sub-h">Falls short</div><ul class="disc-lines">${c.falls_short.map((x) => line(x, ci)).join("")}</ul>` : ""}
      ${c.to_check.length ? `<div class="sub-h">Unclear: a person checks</div><ul class="disc-lines">${c.to_check.map((x) => line(x, ci)).join("")}</ul>` : ""}
      ${c.not_shown.length ? `<div class="sub-h">Not on the data sheet: ask the maker</div><ul class="disc-lines">${c.not_shown.map((x) => line(x, ci)).join("")}</ul>` : ""}
      ${!c.falls_short.length && !c.to_check.length && !c.not_shown.length ? '<p class="meta">Every product line is met on the data sheet.</p>' : ""}
    </div>`).join("");
  const skipped = r.skipped.length ? `<details class="card disc-skip"><summary>${r.skipped.length} page${r.skipped.length === 1 ? "" : "s"} looked at and left out</summary>
      <ul class="items">${r.skipped.map((x) => `<li><b>${esc(x.url.replace(/^library:/, ""))}</b><div class="basis">${esc(x.reason)}</div></li>`).join("")}</ul></details>` : "";
  return `${head}<div class="grid3">${cards || '<div class="card meta">No candidate could be confirmed.</div>'}</div>${skipped}`;
}
function showCandidateLine(ci, rid) {
  const c = S.products.result.candidates[+ci];
  const x = [...c.falls_short, ...c.to_check, ...c.not_shown].find((y) => y.req_id === rid);
  const f = c.compliance.findings.find((y) => y.requirement.req_id === rid);
  const ev = (x.evidence || []).map((s) => `<li><blockquote class="${s.verified ? "" : "unverified-q"}">“${esc(s.quote)}”</blockquote>${srcChip(s)}</li>`).join("") || '<li class="meta">The data sheet does not say.</li>';
  openDrawer(`${c.manufacturer} ${c.product} · ${x.attribute}`, `<div class="kv" style="margin-bottom:10px">${pill(x.status)}
      <span>Spec <b>${esc(fmtReq(x.required))}</b></span><span>Data sheet <b>${esc(x.offered || "–")}</b></span></div>
    <div class="sub-h">Why</div><p>${esc(x.why)}</p>
    <div class="sub-h">What the data sheet says</div><ul class="items">${ev}</ul>
    <div class="sub-h">Spec line</div><blockquote>“${esc(f.requirement.text)}”</blockquote>${srcChip(f.requirement.source)}`);
}
function renderSuppliers(r, env) {
  const rows = r.vendors.map((v, i) => `<tr>
      <td><b>${v.rank}. ${esc(v.name)}</b><div class="meta">${esc(v.capability)}</div>${v.website ? `<div class="meta">${esc(v.website)}</div>` : ""}</td>
      <td>${esc(v.location || "–")}${r.region ? `<div class="meta">${v.region_confirmed ? "✓ in " + esc(r.region) : "not confirmed as " + esc(r.region)}</div>` : ""}</td>
      <td>${Object.entries(v.must_have).map(([k, ok]) => `<span class="tag ${ok ? "" : "muted"}">${ok ? "✓" : "?"} ${esc(k)}</span>`).join(" ") || "–"}</td>
      <td>${v.sources_count}</td>
      <td>${pill(v.status, "", `data-vend="${i}" title="Click for the quotes"`)}</td></tr>`).join("");
  const dropped = r.dropped.length ? `<details class="card disc-skip"><summary>${r.dropped.length} compan${r.dropped.length === 1 ? "y" : "ies"} named by the model but not confirmed by the pages (left out)</summary>
      <ul class="items">${r.dropped.map((x) => `<li><b>${esc(x.name)}</b><div class="basis">${esc(x.reason)}</div></li>`).join("")}</ul></details>` : "";
  return `<div class="card headline disc-head">
      <div><div class="label">Trade</div><div class="big sm">${esc(r.trade)}</div>${r.region ? `<div class="meta">in ${esc(r.region)}</div>` : ""}</div>
      <div><div class="label">Companies found</div><div class="big">${r.vendors.length}</div><div class="meta">from ${r.pages_read} page${r.pages_read === 1 ? "" : "s"}</div></div>
      <div style="flex-basis:100%"><ul class="why-list">${env.human_review_reasons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>${searchedLine(r, env)}</div></div>
    <div class="card pq-table-card"><table class="pq-table disc-table"><thead><tr><th>Company</th><th>Where</th><th>Must have</th><th>Pages</th><th>Fit</th></tr></thead><tbody>${rows || '<tr><td colspan="5" class="meta">No company confirmed.</td></tr>'}</tbody></table></div>${dropped}`;
}
function showVendor(i) {
  const v = S.suppliers.result.vendors[+i];
  const ev = v.evidence.map((s) => `<li><blockquote>“${esc(s.quote)}”</blockquote>${srcChip(s)}${s.url ? ` <a class="meta" href="${esc(s.url)}" target="_blank" rel="noopener">open page</a>` : ""}</li>`).join("");
  openDrawer(v.name, `<div class="kv" style="margin-bottom:10px">${pill(v.status)}<span>Pages <b>${v.sources_count}</b></span>${v.location ? `<span>Where <b>${esc(v.location)}</b></span>` : ""}</div>
    <div class="sub-h">Next step <span class="appr">NEEDS SIGN-OFF</span></div><p>${esc(v.next_step)}</p>
    <div class="sub-h">What the pages say (each quote checked)</div><ul class="items">${ev}</ul>`);
}
async function runDiscovery(form) {
  if (S.locked) { tab = "upload"; render(); toast("Enter the access code to run live checks."); return; }
  if (busy || runCtl) return;
  const d = Object.fromEntries(new FormData(form));
  const products = form.id === "fProducts";
  busy = true; render();
  const prog = $("#progress"); prog.hidden = false;
  prog.innerHTML = `<span class="pstep running"><span class="spinner"></span> ${products ? "Finding and checking equivalent products" : "Finding suppliers"}…</span>`;
  try {
    S = await call("POST", products ? "/api/run/products" : "/api/run/suppliers", { ...d, where: d.where || "library" });
    prog.innerHTML = `<span class="pstep done">✓ ${products ? "Equivalent products checked" : "Suppliers found"}</span><span class="grow"></span>${progClose()}`;
  } catch (e) { toast((products ? "Product search" : "Supplier search") + " failed: " + e.message); prog.hidden = true; }
  busy = false; tab = "discover"; render();
  setTimeout(() => { prog.hidden = true; }, 4000);
}

/* ---------- 4. risk ---------- */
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
  return `<div class="card chart-card"><div class="legend">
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

/* ---------- 5. trail ---------- */
function renderTrail() {
  const envs = [];
  if (S.requirements) envs.push(["Spec requirements (shared by all vendors)", S.requirements]);
  for (const v of S.project.vendors) if (S.compliance[v.vendor_id]) envs.push(["Spec compliance · " + v.name, S.compliance[v.vendor_id]]);
  if (S.leveling) envs.push(["Bid leveling", S.leveling]);
  for (const v of S.project.vendors) if (S.prequal[v.vendor_id]) envs.push(["Pre-qualification · " + v.name, S.prequal[v.vendor_id]]);
  if (S.risk) envs.push(["Delivery risk", S.risk]);
  if (S.products) envs.push(["Equivalent products", S.products]);
  if (S.suppliers) envs.push(["New suppliers", S.suppliers]);
  if (!envs.length) return renderEmpty();
  const tot = envs.reduce((a, [, e]) => ({ cost: a.cost + (e.meta.cost_usd || 0), calls: a.calls + (e.meta.llm_calls || 0) }), { cost: 0, calls: 0 });
  return `<div class="card" style="margin-bottom:14px"><div class="kv"><span>Specialist runs <b>${envs.length}</b></span><span>Model calls <b>${tot.calls}</b></span><span>Total cost <b>$${tot.cost.toFixed(2)}</b></span></div></div>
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
    const head = d.header || [], rows = d.rows || [];
    body = `<table class="csv"><thead><tr><th>row</th>${head.map((h) => `<th>${esc(h)}</th>`).join("")}</tr></thead><tbody>${
      rows.map((cells, i) => `<tr class="${i + 2 === src.row ? "hl" : ""}" ${i + 2 === src.row ? 'id="hit"' : ""}><td>${i + 2}</td>${cells.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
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
  renderPageHead();
  document.querySelectorAll(".step").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  const empty = !Object.keys(S.compliance).length && !S.leveling && !S.risk && !Object.keys(S.prequal).length && !S.products && !S.suppliers;
  $("#main").innerHTML = tab === "upload" ? renderUpload() : tab === "discover" ? renderDiscover() : empty ? renderEmpty() :
    tab === "leveling" && !S.leveling && !S.can.leveling ? renderUnavailable("Bid leveling needs at least one seller’s price offer: upload a bid, or tick “also contains the price offer” when adding the seller") :
    tab === "risk" && !S.risk && !S.can.risk ? renderUnavailable("Delivery risk needs the project schedule and a procurement log (CSV files, under “More options” when you create the project)") :
    tab === "prequal" && !Object.keys(S.prequal).length && !S.can.prequal ? renderUnavailable("Pre-qualification needs each seller’s company papers (insurance certificate, bonding letter, safety record): add them on each seller’s card") :
    tab === "compliance" ? renderCompliance() : tab === "leveling" ? renderLeveling() : tab === "prequal" ? renderPrequal() : tab === "risk" ? renderRisk() : renderTrail();
  if (tab === "leveling") drawDumbbell();
  if (tab === "risk") drawRanges();
}

/* ---------- buyer-added requirements ---------- */
async function addRequirement(form) {
  const d = Object.fromEntries(new FormData(form));
  try {
    S = await call("POST", "/api/requirements/add", { ...d, critical: !!form.critical.checked });
    buyerOpen = true; filter = "all";
    const n = Object.keys(S.pending_buyer || {}).length;
    toast(n ? `Added. Press “Check” to check it for ${n} seller${n === 1 ? "" : "s"}.` : "Added. It will be checked in the next run.");
  } catch (e) { toast(e.message); return; }
  render();
}

async function runBuyerChecks() {
  if (S.locked) { tab = "upload"; render(); toast("Enter the access code to run live checks."); return; }
  const todo = Object.keys(S.pending_buyer || {});
  busy = true; render();
  const prog = $("#progress"); prog.hidden = false;
  try {
    for (let i = 0; i < todo.length; i++) {
      prog.innerHTML = `<span class="pstep running"><span class="spinner"></span> Checking new requirements · ${esc(vendorName(todo[i]))} (${i + 1} of ${todo.length})</span>`;
      S = await call("POST", "/api/run/buyer_checks", { vendor_id: todo[i] });
      busy = i < todo.length - 1; render();
    }
    prog.innerHTML = `<span class="pstep done">✓ New requirements checked for ${todo.length} seller(s)</span><span class="grow"></span>${progClose()}`;
  } catch (e) { toast("Check failed: " + e.message); }
  busy = false; buyerOpen = true; filter = "buyer"; render();
  setTimeout(() => { prog.hidden = true; }, 4000);
}

async function relevel() {
  busy = true; render();
  try { S = await call("POST", "/api/run/leveling"); toast("Bid leveling updated."); }
  catch (e) { toast("Leveling failed: " + e.message); }
  busy = false; render();
}

/* ---------- runs ---------- */
// switch to another recorded demo project and show its recorded run straight away
async function openDemo(id) {
  if (busy || (S.source === "demo" && S.demo_id === id && S.mode !== "empty")) return;
  if (!(await leaveRun())) return;
  busy = true; renderHeader();
  try {
    S = await call("POST", "/api/project/demo", { demo: id });
    if (S.can.replay) S = await call("POST", "/api/replay");
    tab = "compliance";
  } catch (e) { toast(e.message); }
  busy = false; render();
}

async function replay() {
  if (!(await leaveRun())) return;
  busy = true; renderHeader();
  try { S = await call("POST", "/api/replay"); } catch (e) { toast(e.message); }
  busy = false; render();
}

async function runLive(skipConfirm = false) {
  if (runCtl || busy) { toast(runCtl ? "A run is already in progress. Stop it first (Stop, at the top)." : "Please wait for the current step to finish."); return; }
  if (S.locked) { tab = "upload"; render(); toast("Enter the access code to run live checks."); return; }
  const vs = S.project.vendors, nb = S.can.leveling ? vs.filter((v) => v.bid).length + (S.project.checklist ? 0 : 1) : 0;
  const pqs = vs.filter((v) => v.prequal), calls = vs.length + 1 + nb + pqs.length;
  const parts = [`${vs.length} compliance check${vs.length === 1 ? "" : "s"}`].concat(nb ? ["bid leveling"] : [], pqs.length ? ["pre-qualification"] : [], S.can.risk ? ["delivery risk"] : []);
  const ok = skipConfirm === true || confirm(`Run the specialists now?\n\n${parts.join(", then ")}.\nAbout ${calls} model calls, roughly $${(0.15 * vs.length + 0.07 * nb + 0.06 * pqs.length + 0.02).toFixed(2)} and ${Math.max(1, Math.round(calls * 0.5))}-${Math.round(calls * 0.7) + 1} minutes.`);
  if (!ok) return;
  busy = true;
  const ctl = runCtl = new AbortController(), sig = ctl.signal;
  const steps = vs.map((v) => ({ label: "Compliance · " + v.name, run: () => call("POST", "/api/run/compliance", { vendor_id: v.vendor_id }, sig), tab: "compliance" }))
    .concat(nb ? [{ label: "Bid leveling", run: () => call("POST", "/api/run/leveling", null, sig), tab: "leveling" }] : [],
            pqs.map((v) => ({ label: "Pre-qualification · " + v.name, run: () => call("POST", "/api/run/prequal", { vendor_id: v.vendor_id }, sig), tab: "prequal" })),
            S.can.risk ? [{ label: "Lead time + delivery risk", run: () => call("POST", "/api/run/risk", null, sig), tab: "risk" }] : []);
  const prog = $("#progress");
  prog.hidden = false;
  const state = steps.map(() => "pending");
  let stepT0 = Date.now();
  const paint = (i) => {
    const live = runCtl === ctl;
    prog.innerHTML = steps.map((s, k) => `<span class="pstep ${state[k]}">${state[k] === "running" ? '<span class="spinner"></span>' : state[k] === "done" ? "✓" : state[k] === "failed" ? "✕" : state[k] === "stopped" ? "■" : "○"} ${esc(s.label)}${state[k] === "running" ? ` <span class="meta tabnum">${Math.round((Date.now() - stepT0) / 1000)} s</span>` : state[k] === "stopped" ? ' <span class="meta">stopped</span>' : ""}</span>`).join("")
      + `<span class="grow"></span>${live ? '<button class="btn small stop" data-do="stoprun">Stop</button>' : ""}${progClose()}`;
  };
  const timer = setInterval(paint, 1000);
  renderHeader(); if (tab === "upload") render();
  paint(-1);
  let stopped = false;
  try {
    S = await call("POST", "/api/reset", null, sig); tab = "compliance"; render();
    for (let i = 0; i < steps.length; i++) {
      if (sig.aborted) throw new DOMException("stopped", "AbortError");
      state[i] = "running"; stepT0 = Date.now(); paint(i);
      S = await steps[i].run();
      state[i] = "done"; tab = steps[i].tab; render(); paint(i);
    }
  } catch (e) {
    stopped = sig.aborted;
    const i = state.indexOf("running");
    if (stopped) { state.forEach((s, k) => { if (s === "running" || s === "pending") state[k] = "stopped"; }); toast("Run stopped. Steps that finished are kept."); }
    else { if (i >= 0) state[i] = "failed"; toast("Run failed: " + e.message); }
    paint(i);
  }
  clearInterval(timer);
  if (runCtl === ctl) runCtl = null;
  busy = false; render();
  if (!stopped) setTimeout(() => { if (!runCtl) prog.hidden = true; }, 6000);
}

/* ---------- events ---------- */
document.addEventListener("click", (ev) => {
  const c = ev.target.closest(".clamp");
  if (c) { c.classList.toggle("open"); return; }
  const dk = ev.target.closest("[data-demo]");
  if (dk) { openDemo(dk.dataset.demo); return; }
  const t = ev.target.closest("[data-tab],[data-filter],[data-finding],[data-pq],[data-cand],[data-vend],[data-src],[data-act],[data-remove],[data-rmreq],[data-lang],[data-rename],[data-open]");
  if (!t) return;
  if (t.dataset.lang) { lang = t.dataset.lang; render(); return; }
  if (t.dataset.open) {
    leaveRun().then((ok) => ok && call("POST", "/api/project/open", { project_id: t.dataset.open })).then((j) => {
      if (!j) return;
      S = j; recent = null; tab = "upload"; render(); toast("Project opened. Results from earlier runs are not kept; run it again to see them.", true);
    }).catch((e) => toast(e.message));
    return;
  }
  if (t.dataset.rename) { startRename(t.dataset.rename); return; }
  if (t.dataset.rmreq) {
    ev.preventDefault();
    if (!confirm(`Remove ${t.dataset.rmreq}? Its results are removed from every seller.`)) return;
    call("POST", "/api/requirements/remove", { req_id: t.dataset.rmreq }).then((j) => { S = j; buyerOpen = true; render(); }).catch((e) => toast(e.message));
    return;
  }
  if (t.dataset.act === "buyercheck") { ev.preventDefault(); runBuyerChecks(); return; }
  if (t.dataset.act === "relevel") { relevel(); return; }
  if (t.dataset.remove) {
    if (!confirm(`Remove ${vendorName(t.dataset.remove)} and their uploaded files?`)) return;
    call("POST", "/api/upload/remove_vendor", { vendor_id: t.dataset.remove }).then((j) => { S = j; render(); }).catch((e) => toast(e.message));
  }
  else if (t.dataset.act === "demo") {
    leaveRun().then((ok) => ok && call("POST", "/api/project/demo")).then((j) => { if (j) { S = j; tab = "compliance"; render(); } }).catch((e) => toast(e.message));
  }
  else if (t.dataset.tab) { tab = t.dataset.tab; render(); }
  else if (t.dataset.filter) { filter = t.dataset.filter; render(); }
  else if (t.dataset.finding) { const [vid, rid] = t.dataset.finding.split("|"); showFinding(vid, rid); }
  else if (t.dataset.pq) { const [vid, cid] = t.dataset.pq.split("|"); showPrequal(vid, cid); }
  else if (t.dataset.cand) { const [ci, rid] = t.dataset.cand.split("|"); showCandidateLine(ci, rid); }
  else if (t.dataset.vend) showVendor(t.dataset.vend);
  else if (t.dataset.src) { showDoc(JSON.parse(t.dataset.src)); }
  else if (t.dataset.act === "replay") replay();
  else if (t.dataset.act === "live") runLive();
});
document.addEventListener("submit", (ev) => {
  if (ev.target.matches("#fProject,#fVendor")) { ev.preventDefault(); submitUpload(ev.target); }
  else if (ev.target.matches("#fPrice")) { ev.preventDefault(); submitPrice(ev.target); }
  else if (ev.target.matches("#fPapers")) { ev.preventDefault(); submitPapers(ev.target); }
  else if (ev.target.matches("#fRevision")) { ev.preventDefault(); submitRevision(ev.target); }
  else if (ev.target.matches(".rename")) { ev.preventDefault(); saveRename(ev.target); }
  else if (ev.target.matches("#fUnlock")) { ev.preventDefault(); unlock(ev.target); }
  else if (ev.target.matches("#fReq")) { ev.preventDefault(); addRequirement(ev.target); }
  else if (ev.target.matches("#fProducts,#fSuppliers")) { ev.preventDefault(); runDiscovery(ev.target); }
  else if (ev.target.matches("#fReview")) { ev.preventDefault(); submitReview(ev.target, ev.submitter ? ev.submitter.value : "override"); }
});
$("#btnReplay").addEventListener("click", replay);
$("#btnLive").addEventListener("click", () => (runCtl ? stopRun() : runLive()));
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
  if (want.startsWith("demo-")) { await openDemo(want.slice(5)); }
  else if (want === "demo") {
    if (S.source !== "demo" || S.demo_id !== (S.demos[0] || {}).id) S = await call("POST", "/api/project/demo");
    if (S.mode === "empty" && S.can.replay) await replay(); else render();
  }
  if (want) history.replaceState(null, "", "/app");
})();
window.addEventListener("hashchange", () => {
  if (location.hash === "#upload") { tab = "upload"; render(); history.replaceState(null, "", "/app"); }
  else if (location.hash === "#demo" || location.hash.startsWith("#demo-")) location.reload();
});

window.onThemeChange = () => { if (S) render(); };

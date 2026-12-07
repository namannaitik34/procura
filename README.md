# Procura: procurement specialist agents for construction

[![CI](https://github.com/namannaitik34/procura/actions/workflows/ci.yml/badge.svg)](https://github.com/namannaitik34/procura/actions/workflows/ci.yml)

Kaya Amber hackathon, **Track 03: Vertical Agents** (Student division).

**Live demo: https://procura-17wy.onrender.com**. The recorded run opens instantly at
[/app#demo](https://procura-17wy.onrender.com/app#demo). Uploads and live runs need the access code from the
team. The free host sleeps when idle, so the first visit can take about a minute.

Procura is a suite of specialist agents that a general agent such as Amber can call over **MCP**.
Each specialist does one procurement job deeply. Every answer is structured JSON, cites the exact
document page it came from (checked by code, not just claimed by the model), carries a confidence
score, and hands off to a human when it isn't sure.

## Quick start

You need **Python 3.10+**. An API key is only needed for live runs: the recorded demo, the tests, lead time and
delivery risk all run without one.

**1. Get the code and install it** (one command, about a minute):

```powershell
git clone https://github.com/namannaitik34/procura.git; cd procura; pip install -e ".[dev]"
```

**2. Open the app with the recorded run** (no key, nothing billed). Press Enter at the key prompt to skip it:

```powershell
.\run_ui.ps1
```

It opens http://127.0.0.1:8765. On macOS or Linux, run `python -m procura.ui` and open that address. With Docker
instead of Python: `docker compose up`.

**3. Check that everything works** (no key, about 20 seconds, 275 tests):

```powershell
python -m pytest -q
```

**4. Run it live on your own documents.** Restart the app and paste an Anthropic API key at the hidden prompt, then
upload a spec and each seller's submittal on the Documents tab and press **Run live**. Or from the command line:

```powershell
python -m procura.cli compliance --spec data/project_alpha/spec/262413_switchboards.md --submittal data/project_alpha/submittals/vendor_b_calder.md --vendor "Calder Power Systems"
```

**5. Connect Amber (or any MCP client).** Add this to the client's MCP settings:

```json
{ "mcpServers": { "procura": { "command": "python", "args": ["-m", "procura.server"],
  "cwd": "<path to this repo>", "env": { "ANTHROPIC_API_KEY": "<your key>" } } } }
```

No key and no internet? `.\run_private.ps1` runs the same specialists on a free open-weight model on your own
computer (see "Private deployment"). Trouble installing on Windows: see the note under "Setup".

### Models, rough cost and response time per run

| What you run | Model | Rough cost | Response time |
|---|---|---|---|
| Compliance check, one seller | Claude Opus 5.5 (`claude-opus-5-5`, default) | about $0.15 | about 45 s |
| Full chain: compliance for 3 sellers, bid leveling, delivery risk | Claude Opus 5.5 | about $0.60 | about 3 min |
| Pre-qualification, one seller | Claude Opus 5.5 | about $0.06 | about 20 s |
| Compliance on real catalogues, 3 sellers, 38 pages | Claude Opus 5.5 | about $2 | about 12 min |
| The same kind of job, cheapest | Claude Haiku 5.5 (`PROCURA_MODEL=claude-haiku-5-5`) | $0.03 to $0.18 | 3 to 19 min |
| Equivalent products / new suppliers (web search) | Claude Opus 5.5 | about $0.50 / $0.10 (estimate) | 1 to 3 min |
| Lead time, delivery risk, spec coverage, quote re-check | none (code only) | $0 | under 2 s |
| Private deployment | open-weight model via Ollama (e.g. `qwen3:8b`) | $0 | minutes to hours, depends on your GPU |
| Any OpenAI-compatible server (OpenAI, Azure, vLLM, LM Studio) | the model you name | what that server charges | depends on the server |

Every run reports its own model, token count, cost and time in its output, and `PROCURA_MAX_COST_USD` stops a run
before it can pass a spending cap. Measured runs and prices are under "Models, cost, latency".

## The suite

| # | Specialist | Status | Input → Output |
|---|---|---|---|
| 1 | **Spec & submittal compliance** | ✅ built | spec section + vendor submittal → per-requirement complies / deviates / missing / needs_review, with spec and submittal citations |
| 2 | **Bid leveling** | ✅ built | bids + scope checklist + compliance reports → common-scope line-up, hidden exclusions, arithmetic check, priced gaps, adjusted totals, award recommendation with reasons |
| 3 | **Lead-time prediction** | ✅ built | procurement-log item + history → P10/P50/P90 arrival dates, every driver and assumption cited |
| 4 | **Schedule & delivery risk** | ✅ built | schedule + procurement log + bid leveling → ranked risks, P(late), slip beyond float, what-if actions |
| 5 | **Vendor pre-qualification** | ✅ built | seller's company papers + criteria (+ bid leveling) → per-criterion meets / fails / missing / expires too soon / needs review, a prequalified / conditional / not prequalified decision, the documents to request, and whether the recommended award can stand |
| 6 | **Product discovery** | ✅ built | item + spec (+ the late product) → equivalent products from other manufacturers, each data sheet checked against the spec's product lines: likely equivalent / unconfirmed / falls short, with the lines it meets, misses or does not show |
| 7 | **Vendor & subcontractor discovery** | ✅ built | trade + region + must-haves → real companies from public pages, every name, capability, location and must-have quoted and checked, ranked, each with its next step (pre-qualification) |
| 8 | **Private deployment** | ✅ built | the same specialists on an open-weight model served locally (Ollama), offline mode that blocks every outside connection, local library search, one command: `.\run_private.ps1` |
| 9 | **Interface checks** | ✅ built | each package's submittal + which package feeds which → fault duty (transformer or generator fault current against each board's short-circuit or withstand rating), voltage / phase / frequency match, capacity, transformer secondary protection, bus vs main, ground-fault rule: pass / investigate / fail / indeterminate, every number shown |

Specialists chain: compliance deviations feed bid leveling; the leveled bids feed pre-qualification (bonding is
checked against each seller's own leveled bid) and the awarded vendor's lead time feeds the risk agent. When the
award's lead time is too long, product discovery looks for equivalents, and vendor discovery widens the bidder list;
new companies then go through pre-qualification. Interface checks look across packages: each one can meet its own spec
while the pair does not work together (a 42 kA board on a transformer that can deliver 45 kA).

## How it avoids making things up

```
 spec ──► ① LLM extracts requirements (verbatim quote + page)
          ② code verifies each quote exists in the spec ── invented → dropped + reported
 submittal ──► ③ LLM finds evidence per requirement (verbatim quote + page)
          ④ code verifies each evidence quote ─────────── unverifiable → needs_review
          ⑤ code re-checks numbers with unit normalization (65 kA = 65,000 A)
               model and code disagree → needs_review, human flagged
          ⑥ code sets confidence from evidence strength + rolls up a recommendation
```

The model reads, and the code verifies. The model never sets its own confidence.

Two more checks make sure nothing slips through the gaps:

- **Spec coverage** (`procura/coverage.py`). Code splits the spec into its numbered paragraphs, without the model, and
  matches every extracted requirement back to its paragraph. Each result says, for example, "89 of 96 normative
  paragraphs have at least one requirement; not covered, for review: 1.2.A, 1.5.A.5, ...". A skipped paragraph is
  named, not hidden. Part 3 (installation) is counted separately because a product submittal cannot show it.
- **Independent quote re-check** (`eval/recheck_quotes.py`). A second checker, sharing no code with `grounding.py`
  (its own file reading, its own letters-and-digits-only matching), re-opens every document and confirms every quote
  Procura marked verified is on the cited page. It runs in CI on the recorded demo results and inside every
  compliance evaluation. On real run 3 below it confirmed every verified quote in the four saved results (147 in the
  extraction; 203, 204 and 174 in the Eaton, Siemens and Square D results, spec quotes included), 0 disagreements.

| Evidence level | Meaning | Confidence |
|---|---|---|
| `exact` | verified quote, same value as spec, numeric check passes | 0.98 |
| `normalized` | verified quote, numeric check passes after unit conversion | 0.98 |
| `textual` | verified quote, qualitative requirement | 0.96 |
| `none` | requirement not addressed (status `missing`) | 0.81 |
| `inferred` | no verifiable quote, or model and code disagree | ≤ 0.40 → human |

Confidence is set by code from the evidence level, and the numbers are measured, not chosen: see
[Confidence calibration](#confidence-calibration-2026-12-07). A `needs_review` finding is capped at 0.40 and handed to
a person.

## How bid leveling prices what a bid leaves out

Bids for the same package rarely cover the same things. For every checklist item a bid excludes, puts "by others"
or stays silent on, the leveler adds a plug price, always with its basis cited:

1. **Median of what the other bidders priced that item at.** For example, Calder excludes freight, so the plug is
   the median of Northbridge's $39,000 and Westmark's $18,500.
2. **The estimator's checklist allowance**, if no other bidder priced the item separately.
3. **Unpriced.** If neither exists, the gap goes to a person to price. The leveler never invents a number.

It also:
- **Re-adds every bid.** Westmark's lines sum to $1,058,500, but its stated total is $1,048,500. That gets flagged,
  and the higher figure is carried until the bidder confirms.
- **Uses the compliance report.** A priced alternate that cures a deviation is added (Calder: copper bus +$58,400).
  An uncured critical deviation makes the bid ineligible (Calder: 50 kA vs 65 kA). A cure the bidder offered without
  a price makes the bid *conditional*.
- **Flags commercial risk**: escalation clauses, short validity, advance payment, and exclusions that aren't on the
  checklist.

On the sample data, Calder's $962,000 is the lowest base bid, but it levels to $1,100,400 and is technically
unacceptable. The recommendation is Westmark at $1,074,000, conditional on pricing the missing arc-energy-reduction
switches, with Northbridge as runner-up at +$110,500.

## How lead time and delivery risk work

These two are **deterministic, with no LLM**. They take facts that the document specialists have already verified,
plus schedule and history tables, and run a Monte Carlo simulation (4,000 runs per item, seeded so results are
reproducible). Every number cites a CSV row. Cost per run is $0, and the run takes under 2 seconds.

A vendor's "44-48 weeks" is not a delivery date. The forecast combines:
1. **When the vendor's clock starts.** "After receipt of order" and "after approved drawings" are very different.
   If the submittal isn't approved yet (not submitted, under review, or *revise and resubmit*), a review cycle is
   sampled from the project's submittal history.
2. **How much quotes slip.** Actual vs quoted ratios for that equipment category are bootstrapped from the lead-time
   history. With fewer than 3 records it falls back to pooled data, lowers its confidence and asks a human.
3. **Transit** (stated as an assumption).

Delivery risk links the schedule to the procurement log by normalized equipment tag ("ATS 1" = "ATS-1"), so records
in only one system get flagged instead of dropped. It computes **P(late)** against need-by (install start minus a
receiving buffer) and the **expected slip beyond total float**, then re-runs the simulation for each action. That
way every suggestion comes with the probability of being late *after* taking it.

Project Alpha result (as of 2026-11-26):

| Rank | Item | Risk | Why | Best action |
|---|---|---|---|---|
| 1 | Transformer XFMR-1 | high, P(late) 100% | submittal "revise and resubmit": vendor clock not started; 60-70 wk quote | no procurement action recovers it → escalate to PM |
| 2 | Switchboard MSB-1 (Westmark, from bid leveling) | high, P(late) 94% | PO not placed, submittal not started, 44-48 wks | fast-track submittal → **10%**; award to Northbridge instead (+$110,500) → only 48% |
| 3-4 | ATS 1, PDU-3 | unlinked | exist in only one system | link the records |
| 5 | Chiller CH-1 | medium, 51% | arrives about on need-by, 20 days float absorbs it | watch |
| 6-7 | Generator, UPS | low | | |

So the cheapest fix for the switchboard is free (move the submittal), not the $110,500 bidder. The agent puts that
trade-off in front of a person, with every input cited.

## How vendor pre-qualification works

Before a contract is awarded, the buyer checks the seller itself: is its insurance big enough and still in force,
can its surety bond this job, is its safety record acceptable, is it licensed and not debarred. Procura reads the
seller's company papers (questionnaire, insurance certificate, bonding letter, carrier's safety letter, declarations)
and checks them against a criteria file, by default [data/reference/prequal_criteria.json](data/reference/prequal_criteria.json).

- **The model reads; code decides.** The model lists every statement that answers a criterion, quoting it. Code
  verifies each quote in the document, then compares the amounts, numbers and years with the requirement itself. When
  the model says "meets" for a $1,000,000 liability limit against $2,000,000, the code's "fails" is used and the
  disagreement is written down.
- **Expiry dates are read from the quote.** A certificate's expiry date must be written in the quoted text (several
  date formats are read), and it is compared with the date the cover must last (`prequal_required_through` in the
  project, else a year from today). A model that misreads the date is caught.
- **Documents that disagree go to a person.** If the questionnaire says EMR 0.86 and the insurance carrier's letter
  says 1.24, the finding is *needs review* whatever the model concluded, and Procura drafts the question to send.
- **Bonding against the actual bid.** With a bid-leveling result, the bonding criterion uses each seller's own leveled
  total. Without one, it is not guessed: a person decides.
- **Award check.** When the leveling result's recommended seller is not fully pre-qualified, the first hand-off reason
  says the award cannot be made yet, and what to ask the seller for. Requests are drafts: a person approves them.

In the demo project each seller has company papers with traps: Calder's liability cover and bonding are too small
and its two safety documents disagree; Westmark, the recommended award, has an insurance certificate that lapses
before delivery, so the award is *conditional* on a renewed certificate. In your own project, add each seller's
papers on its card in the Documents tab ("Company papers": a separate file, or "in the submittal" when the bid
already holds them).

The recorded demo includes this step (Claude Opus 5.5, 2026-12-05): Northbridge *prequalified*, Calder *not
prequalified*, Westmark *conditional*, with every quote verified. `record_prequal.ps1` records it again with your key.

## How interface checks work

Packages come from different sellers, and each is checked against its own spec section. Nobody checks that they fit
together until an engineer does it by hand. `check_interfaces` takes the packages, their submittals and which feeds
which (`[["T-1", "MSB-1"], ["G-1", "ATS-1"], ...]`):

1. **Read.** For each package the model lists its ratings (kVA, voltages, %Z, X"d, short-circuit or withstand rating,
   bus and main ampere ratings, ...) with a verbatim quote. Code checks each quote is on the page and that the number
   is in the quote; anything else is not used.
2. **Check**, with code and the arithmetic shown in every result:

| Check | Rule | How |
|---|---|---|
| Fault duty | NEC 110.10 | Transformer: full-load current ÷ %Z, at nominal %Z and at the low end of the IEEE C57.12.00 tolerance (±7.5 % unless the submittal states its own). Generator: rated current ÷ X"d. Infinite utility source unless you give `utility_fault_mva`; cable impedance ignored. Both make the figure higher, so the screen is conservative. The highest fault any path can deliver is carried down every link. Rating above the worst case: pass. Below nominal: fail. In between: investigate (needs a study with the tested %Z) |
| Voltage, phases, frequency | | Source output against load input, and a UPS bypass input |
| Capacity | | Load's main or ampere rating against the source's full-load current. A transfer switch smaller than its generator fails |
| Transformer secondary protection | NEC 450.3(B), 240.6(A) | Main device no more than 125 % of secondary full-load current, rounded up to the next standard size |
| Bus vs main | | Bus at least the main device rating |
| Ground-fault protection | NEC 230.95 | 1000 A or larger main on a 480Y/277 V class board: GFP stated, or investigate (required on a service disconnect) |

3. **Decide.** Any fail: `conflict`. Else any investigate: `investigate`. Else a missing rating: `incomplete`. Else
   `coordinated`. When two documents give different figures, the worse one is used and the check cannot pass.

This is a screen that tells the engineer of record where to look, not a short-circuit or coordination study. Each
result lists what it does not cover (cable impedance, selective coordination, arc flash, feeder sizing, physical
fit). A synthetic example ships in `data/interfaces_example/`; with its hand-written ratings it runs free and offline:

```powershell
python -m procura.cli interfaces --project data/interfaces_example/project.json --ratings data/interfaces_example/ratings.json
```

It finds one conflict: generator G-1 (2000 kW at 0.8 pf, 3,007 A) feeds a 2600 A transfer switch. Leave out
`--ratings` to have the model read the four data sheets instead (4 calls).

## Reviewer sign-off and Excel export

Every specialist hands to a person what it cannot prove (needs_human). For compliance and pre-qualification runs, that
person's decision is recorded by name:

- **Accept:** the model's status stands. You can't accept a finding the model left as needs_review; a person has to
  pick a status for it.
- **Set status:** the person picks the final status (complies / deviates / missing, or for pre-qualification meets /
  fails / missing / expires too soon). A reason is required.

Decisions go to `runs/<run_id>.reviews.jsonl`, appended and never rewritten. A later decision on the same item replaces
the earlier one in the result, and both stay in the log. The model's own result is never changed, and if a re-run
changes the model's status on an item, the old decision on it no longer applies. A compliance run is ready to sign
when no hand-off is left open; its final recommendation is then recomputed from the person's statuses with the same
rule the specialist uses.

The Excel export has three sheets:
- **Summary:** model vs final recommendation, open hand-offs, reviewers.
- **Findings:** one row per requirement, with the spec's words, the seller's value, the model's status and confidence,
  the verified quote and page, then the reviewer, decision, final status and reason.
- **Decision log:** every decision, in order.

It is written with no extra library. Text that starts with `=` is stored as text, so a quote from a document never
becomes a formula.

In the app, click any status, decide at the bottom of the panel, and use **Excel** on the seller's card. From the
command line:

```powershell
python -m procura.cli review <run_id>
```

```powershell
python -m procura.cli review <run_id> --item R-2.2.C-1 --reviewer "Asha Rao" --override deviates --reason "Sheet shows 50 kA"
```

```powershell
python -m procura.cli export <run_id> --out review.xlsx
```

The reviewer name is what the person types: a record of who signed, not a login. Put the app behind your own sign-in
(or `PROCURA_ACCESS_CODE`) if names must be proven. In the app, decisions are kept per browser session; when the run
was saved under `runs/`, they are appended to its log too.

## Resubmittals: what changed between revisions

When a seller answers "revise and resubmit", revision B is compared with revision A, with no model call:

- **Each requirement:** resolved, regressed (complied before, not now; or got worse), changed status, changed value,
  unchanged, new or dropped. The worst news is listed first.
- **The documents:** a line-by-line diff of the two submittals, with pages: lines added, removed and changed.
- **Substitutions:** a changed line where the manufacturer, model or catalogue number differs, or a labelled line
  (Manufacturer:, Model:, Cat. No.) has a new value. Ratings, voltages and standards changing are not substitutions.
  A substitution always goes to a person, since most specs allow one only with the engineer's approval.
- **Evidence that is gone:** revision A's verified quotes that revision B no longer contains, so a requirement can't
  keep complying on a sentence the seller deleted.
- **Sign-offs:** reviewer decisions on revision A carry forward only for requirements where nothing changed (same
  status, same value, evidence still there). The rest are listed to review again, with the reason.

Try it on the shipped example (Calder's revision B fixes the 65 kA rating and the copper bus, drops the
arc-energy-reduction switch line and swaps the main breaker for a new catalogue number):

```powershell
python -m procura.cli revisions --old-doc data/project_alpha/submittals/vendor_b_calder.md --new-doc data/project_alpha/submittals/revisions/vendor_b_calder_rev_b.md
```

Add `--old <run_id or JSON> --new <run_id or JSON>` (the two compliance runs) for the per-requirement comparison and
the sign-offs. MCP tool: `compare_submittal_revisions`.

In the app, add a seller's **Resubmittal** on the Documents tab. On the Spec compliance tab:
- **Compare documents** is free and needs no model.
- **Check the resubmittal** runs one compliance check on revision B against the same requirement list, then compares
  each requirement.
- **Use the resubmittal** makes revision B the seller's submittal. Its check replaces the old one, and the sign-offs
  that still hold carry over. The old file is kept as the previous submittal.

The demo project ships Calder's revision B, so the document comparison can be tried with no key.

## How product discovery works

When the chosen product is late or unavailable (in the demo, Westmark's switchboard quotes 44 to 48 weeks), the team
needs a true equivalent quickly. Procura:

1. asks the model for a few search queries from the item and its key ratings;
2. searches the web (the model's server-side web search tool returns result links only) or, offline, a local
   library of data sheets ([data/library/products](data/library/products)), and **downloads each page itself** with
   the same fenced fetcher used for document links, so the text it checks against never comes from the model;
3. asks the model whose product each page describes, with a quote; code checks the quote is on the page and drops
   pages that are not data sheets, the unavailable maker, and repeats (each with the reason, shown in the app);
4. checks each candidate's data sheet against the spec's **Part 2 product lines** with the compliance specialist, so
   every quote is verified and every number re-checked with units. Submittal paperwork (shop drawings, test
   reports) is not something a data sheet can show, so it is left out;
5. ranks: **likely equivalent** (every critical line met), **unconfirmed** (the sheet is silent or unclear on a
   critical line: ask the maker), **falls short** (a critical line deviates). When the model and the unit check
   disagree (it called 50 kA compliant against "at least 65 kA"), the line goes to a person.

A substitution always needs the engineer of record's approval, so the result always asks for a person.

## How vendor discovery works

Finding new suppliers often depends on someone's contact list. Procura searches public pages for the trade and region
(supplier directories, association member lists, company pages), downloads them, and asks the model to list the
companies they show, quoting each company's name, what it does, where it is and each must-have the buyer gave (for
example `UL 891`). Code checks every quote on the page: a company whose name or capability cannot be found is
**dropped and listed**, and a region or must-have counts only when a verified quote contains it. The same company on
several pages is merged and each page adds a source. Ranking: must-haves met, region confirmed, number of pages.
Companies already known (the current bidders) are left out. Public pages cannot show insurance or bonding, so every
company comes with its next step: the pre-qualification questionnaire. A person decides whom to contact.

The demo searches a small invented library ([data/library/vendors](data/library/vendors)); with a cloud key and
"Where to look: The web" it searches the real web. `record_discovery.ps1` records both specialists with your key.

## Private deployment (offline, open-weight model)

Data center owners and government projects often cannot send project documents to a public cloud. Procura runs the
same specialists entirely on one machine or a private server:

```powershell
.\run_private.ps1
```

One command: it checks for [Ollama](https://ollama.com/download) (install once), picks a model that fits the GPU
(`qwen3:8b` with 7 GB or more of GPU memory, else `qwen3:4b`), downloads it the first time, starts the local model
server, and opens the app with **offline mode** on. `-Mcp` starts the MCP server for Amber instead; `-Eval` scores the
local model on the same gold answers as the cloud model; `-Model` picks another open-weight model.

What offline mode (`PROCURA_OFFLINE=1`) guarantees:

- **Local model only.** Every specialist uses the open-weight model through Ollama's structured-output (JSON schema)
  mode; the reply is validated with the same Pydantic schemas and passes the same code checks (quotes, units, dates)
  as the cloud model's. A reply that does not fit the schema is retried once, then refused.
- **Nothing leaves the machine.** Inside Procura every connection and DNS lookup that is not to this machine (or the
  private model server named in `OLLAMA_HOST` / `PROCURA_PRIVATE_HOSTS`) is blocked, so a missed code path fails
  loudly instead of sending data out. Cloud keys are removed from the process.
- **No silent truncation.** A local model has a smaller context window. Procura refuses a prompt that would not fit
  (`PROCURA_NUM_CTX`, default 32,768 tokens) instead of letting the server cut the document.
- **Local search.** Discovery searches the local library folder; document links are refused.

Our setup: a laptop with an NVIDIA RTX 3050 Laptop GPU (4 GB), AMD Ryzen 5 7535HS, 16 GB RAM, Windows 11, running
`qwen3:4b`. Accuracy and speed on the gold set are recorded by `.\run_private.ps1 -Eval` in
`eval/results/local_*.txt`. On this laptop the 4B model was far too slow and inaccurate (0/54 on Beta in 4 h 15 min,
with 0 false approvals); see "Local model on a 4 GB laptop GPU" below. For real use, run `qwen3:8b` or larger on a GPU
with 8 GB or more.

## Documents in other languages

Specs, submittals, bids and tables can be in **German, Russian, Ukrainian, French, Spanish, Italian, Polish, Dutch**
(and other languages the model reads), not only English.

- **Quotes stay in the original language**, character for character, and are verified against the document as before.
  They are the proof, so they are never translated.
- **Results in two languages.** When the spec is not in English, each requirement also gets an English translation,
  and each explanation is written in the spec's language as well as English. The app has a **Results in: Deutsch |
  English** switch (statuses and verdicts are translated too).
- **Numbers the way each country writes them:** `65.000 A` and `63,5 kA` (German), `65 000 A` (French, Russian),
  `1.250,5 kVA`, `12,50,000` (India). The decimal mark is detected per document, so `65,000 A` in an English document
  still means sixty-five thousand.
- **Units in Cyrillic:** `А`, `В`, `кА`, `кВ`, `кВ·А`, `кВт`, `Гц`, `мм`, `°С`, `дБА`.
- **Lead times, warranties and periods** in all of those languages ("40–44 Wochen nach Freigabe", "16-20 недель с
  даты заказа", "12 тижнів", "14 à 16 semaines", "5 Jahre", "24 месяца"), including when the vendor's clock starts.
- **Currencies:** $, €, £, ₹/Rs, ₴/грн, ₽/руб, CHF, zł, Kč, kr, with "тыс.", "млн", "Mio." multipliers. Bid leveling
  works in the bids' own currency and shows its symbol. **Bids in different currencies are never converted**: the
  award is flagged for a person to convert at an agreed rate.
- **Files:** text in UTF-8, UTF-16 or older Windows code pages (Cyrillic cp1251, Western cp1252); CSVs separated by
  commas or semicolons (European Excel); dates as `2026-12-15`, `15.12.2026` or `15/12/2026`; checklist columns in
  those languages (Beschreibung, описание, montant, сумма...).

Not yet measured: the accuracy numbers above are from English projects. Buyer-added requirements are explained in
English only, and bid-leveling and delivery-risk reasons are written in English.

## Real tenders: what the app handles for you

These came from running a real public tender (vehicle spare parts, four bidders, in Ukrainian):

- **"Or equivalent".** When the spec allows equivalents (a general clause or one on the line), a different
  brand or part number is not counted as a deviation. It is marked *needs review*, so a person confirms the
  equivalence. Without that clause, a substitute still deviates. This is enforced in code, so every seller is
  treated the same way.
- **Seller names are checked.** If the name you type does not appear on the document's first page, the app
  warns you and shows what the document says. Leave the name blank to use the document's own title. Two sellers
  cannot share a name, and **Rename** fixes a name later.
- **One PDF can be the submittal and the price offer.** Tick "This file also contains the price offer" when
  you upload a seller. If you upload no scope checklist, bid leveling builds one from the spec. Each line is
  quoted from the spec, and any line the model cannot quote is dropped.
- **Bidder eligibility is optional.** By default only technical requirements are checked. Tick "Also check
  bidder eligibility" on the project form to add qualification documents, licences and registrations. These
  are tagged *eligibility* and can be filtered.
- **Reopen a recent project.** Uploaded projects are saved to disk. After a restart, open one from the
  Documents tab. Results from earlier runs are not kept, so run the project again.

## Output format (shared by every specialist)

```json
{
  "specialist": "spec_compliance",
  "result": { "vendor": "...", "findings": [...], "summary": {...}, "recommendation": "revise_and_resubmit" },
  "sources": [{ "doc_id": "vendor_b_calder", "page": 2, "quote": "Short circuit rating: 50 kA ...", "verified": true }],
  "confidence": 0.81,
  "needs_human": true,
  "human_review_reasons": ["R-2.4.B-1 (overall height): needs_review, confidence 0.35", "..."],
  "meta": { "model": "claude-opus-5-5", "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "latency_s": 0.0 },
  "run_id": "20261126T101500Z-a1b2c3"
}
```

Schemas live in [procura/schemas.py](procura/schemas.py).

## Setup

Requires Python 3.10+ and an Anthropic API key, or, for private deployment, [Ollama](https://ollama.com/download)
and no key at all (see "Private deployment").

```powershell
pip install -e ".[dev]"
```

```powershell
$env:ANTHROPIC_API_KEY = "sk-ant-..."
```

> **Windows note:** if `pip install` fails with a long-path error (common with the Microsoft Store Python),
> install the dependencies to a short folder and point `PYTHONPATH` at it:
> `pip install --target C:\pydeps anthropic pydantic pypdf "mcp>=2.3,<3" starlette uvicorn python-multipart pytest`, then `$env:PYTHONPATH="C:\pydeps;."`.

### Docker

```powershell
docker compose up
```

Opens on http://127.0.0.1:8765 with the recorded demo; no key needed. For live runs set `ANTHROPIC_API_KEY` (and
`PROCURA_ACCESS_CODE` if other people can reach the port) in your shell or a `.env` file first. Run logs are kept in
a Docker volume. Other commands use the same image, for example the MCP server: `docker run --rm -i procura procura-mcp`.
CI builds the image, runs the tests inside it and loads the UI on every push.

## Demo UI

A local web page over the same specialists Amber calls over MCP:

```powershell
.\run_ui.ps1
```

It opens http://127.0.0.1:8765. Paste an API key at the hidden prompt to enable live runs, or press Enter to skip.

- **http://127.0.0.1:8765/** is the product home page: what Procura is, how it's used, the four specialists, why it
  stands out, an honest comparison with Procore, Kaya, DESTINI Bid Day and Datagrid (from their public pages),
  measured results and known limits.
- **http://127.0.0.1:8765/app** is the tool itself. `/app#demo` opens it with the recorded run loaded, `/app#upload`
  on the Documents tab.

- **Load recorded run** replays the real Claude Opus 5.5 run from 2026-11-26 (`demo/snapshot/`). It's instant, free and
  needs no key, which makes it good for recording the video.
- **Run live** re-runs the whole chain (3 compliance checks, bid leveling, delivery risk) with live
  progress: about 7 model calls, ~$0.66 and 3-4 minutes.

Tabs:
0. **Documents**: check your own documents. The **engineer** creates a project by uploading the spec, plus an optional
   scope checklist (needed for bid leveling) and an optional schedule + procurement log (needed for delivery risk).
   Each **seller** then adds their submittal and, optionally, their bid (up to 6 sellers). PDF with a text layer,
   Markdown or plain text, **uploaded or pasted as a link**: a public `https` link to a PDF, text/CSV file or web
   page (articles are converted to text with page markers), including "anyone with the link" Google Drive and
   Dropbox share links. Links are fetched safely: https only, every host and redirect must resolve to a public
   address (private, loopback and cloud-metadata ranges are refused), 20 MB cap, timeout. The document viewer shows
   where a linked file came from. Every file is opened with the specialists' own loader on upload, so a scanned PDF is refused
   straight away instead of failing in a paid run. Files are saved under `uploads/<project>/` on this computer, with
   names chosen by the server. The checklist can be plain text, one item per line (`Freight to site | 20000`), a CSV with
   `description` and `allowance_usd` columns, or the JSON format in `data/project_alpha/bids/`. Then press
   **Run live**. **Back to the demo project** returns to the recorded run.
1. **Spec compliance**: headline numbers, one card per seller with a status bar, and **Your own requirements**:
   the buyer can add checks the spec doesn't mention (e.g. "Warranty at least 5 years", optionally a must-have).
   They get ids B-1, B-2… and are labelled "Added by the buyer" instead of citing a spec page; the seller's side is
   still quoted and verified, and numbers are still re-checked with units. Only the new requirements are sent to the
   model, so existing results are kept. A failed must-have makes a seller ineligible in bid leveling, which shows a
   "re-run bid leveling" notice when compliance changed after it ran.
   The matrix itself:: requirement × vendor matrix. Click any status to see the spec quote, the submittal quote, the
   numeric check and the confidence. Click a source to open the document with the exact quote highlighted.
2. **Bid leveling**: recommended award with reasons, a base-bid vs leveled-total chart, and every adjustment and risk
   with its source.
3. **Delivery risk**: arrival ranges against need-by dates, plus ranked risks with what-if actions and
   P(late) after each.
4. **Audit trail**: every Envelope with model, tokens, cost, time, confidence and hand-off reasons, plus the raw JSON.

The server binds to 127.0.0.1 only and serves only the documents of the current project (the demo's are listed in
`demo/project_alpha.json`).

## Deploy (public link)

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/namannaitik34/procura)

`render.yaml` defines one free web service. Render asks for two secrets, which never go into git:

| Variable | What it is |
|---|---|
| `ANTHROPIC_API_KEY` | the key live runs use. Also set a monthly spend limit in the Anthropic Console. |
| `PROCURA_ACCESS_CODE` | a code you give the judges. Uploads and live runs need it. The home page, the recorded demo and the document viewer stay public. |

Each browser gets its own session, so visitors never see each other's uploads or runs. Wrong codes are throttled.
On Render's free plan the service sleeps after 15 idle minutes and takes about a minute to wake: open the link
before a demo. Uploaded files and sessions are lost on restart.

## Run

Check a submittal from the command line:

```powershell
python -m procura.cli compliance --spec data/project_alpha/spec/262413_switchboards.md --submittal data/project_alpha/submittals/vendor_b_calder.md --vendor "Calder Power Systems"
```

Level bids, feeding in compliance reports saved from the command above:

```powershell
python -m procura.cli compliance --spec data/project_alpha/spec/262413_switchboards.md --submittal data/project_alpha/submittals/vendor_b_calder.md --vendor vendor_b_calder > runs/comp_b.json
```

```powershell
python -m procura.cli level --checklist data/project_alpha/bids/scope_checklist.json --bid vendor_a_northbridge=data/project_alpha/bids/bid_vendor_a_northbridge.md --bid vendor_b_calder=data/project_alpha/bids/bid_vendor_b_calder.md --bid vendor_c_westmark=data/project_alpha/bids/bid_vendor_c_westmark.md --compliance vendor_b_calder=runs/comp_b.json
```

Forecast one item, or rank every delivery risk (add `--leveling runs/<leveling>.json --leveling-tag MSB-1` to use
the bid-leveling award):

```powershell
python -m procura.cli leadtime --log data/project_alpha/procurement_log.csv --tag XFMR-1 --as-of 2026-11-26
```

```powershell
python -m procura.cli risk --schedule data/project_alpha/schedule.csv --log data/project_alpha/procurement_log.csv --as-of 2026-11-26
```

Pre-qualify a seller from its company papers (add `--leveling` to check bonding against its leveled bid):

```powershell
python -m procura.cli prequal --doc data/project_alpha/prequal/prequal_vendor_c_westmark.md --vendor-id vendor_c_westmark --vendor "Westmark Switchgear Co." --as-of 2026-11-26 --required-through 2027-12-31 --leveling demo/snapshot/leveling.json
```

Find equivalent products for a late item (searches the web; `--library data/library` searches the sample library):

```powershell
python -m procura.cli products --spec data/project_alpha/spec/262413_switchboards.md --item "4000 A 480 V switchboard, 65 kA fully rated" --unavailable "Westmark Switchgear Co. WSB-4000" --exclude Westmark --requirements demo/snapshot/requirements.json --library data/library
```

Find new suppliers:

```powershell
python -m procura.cli suppliers --trade "UL 891 switchboard manufacturers" --region Texas --must-have "UL 891" --exclude "Northbridge Electric Mfg." --library data/library
```

Or run the whole chain (compliance for every vendor, then leveling, then a check against gold answers):

```powershell
python eval/run_pipeline_eval.py
```

Run as an MCP server (stdio):

```powershell
python -m procura.server
```

MCP client config (Amber or any MCP client):

```json
{
  "mcpServers": {
    "procura": {
      "command": "python",
      "args": ["-m", "procura.server"],
      "cwd": "<path to this repo>",
      "env": { "ANTHROPIC_API_KEY": "sk-ant-..." }
    }
  }
}
```

For a private deployment, use `run_private.ps1 -Mcp` as the command, or set
`"env": { "PROCURA_OFFLINE": "1", "PROCURA_LOCAL_MODEL": "qwen3:4b" }` with Ollama running.

MCP tools: `extract_spec_requirements`, `check_submittal_compliance`, `level_bids`, `prequalify_vendor`,
`predict_lead_time`, `assess_delivery_risk`, `check_interfaces`, `find_equivalent_products`, `find_new_suppliers`,
`record_review_decision`, `export_review_xlsx`, `compare_submittal_revisions`.

Every call is logged to `runs/actions.jsonl` (inputs, each LLM call, tokens, latency, confidence) and the full
output to `runs/<run_id>.json`.

## Tests and evaluation

Offline tests use a fake model that makes realistic mistakes: a wrong verdict, a wrong page, invented evidence and an
invented requirement. They check that the verification layer catches each one:

```powershell
python -m pytest -q
```

**CI** (`.github/workflows/ci.yml`) runs on every push and pull request, on Ubuntu with Python 3.10 and 3.13 and on
Windows with Python 3.13: install, byte-compile every module, the offline tests, the stress test and the independent
quote re-check of the recorded results. A second job builds the Docker image, runs the tests inside it and loads the
UI. It has no API key and no secrets, so it makes no paid model calls; the actions are pinned to commit SHAs.

Re-check any saved result yourself (name a document with `--doc ID=PATH` when two files share a name):

```powershell
python eval/recheck_quotes.py --docs data/project_alpha --docs data/reference demo/snapshot/*.json
```

Stress test: about 3,100 generated cases against the checking code, free and in about 20 seconds. It covers values
written in many styles and units, real passages from the project documents (with noise, gaps, wrong pages, a changed
digit or a made-up sentence), money and lead-time formats, and the lead-time agent over many dates. Each `--seed`
gives a new set of cases; `--scale 3` triples them. The report goes to `eval/results/stress_test.txt`.

```powershell
python eval/stress_test.py
```

### Stress test results (2026-12-07)

| Run | Cases | Failures |
|---|---|---|
| Default (seed 1) | 3,100 | 0 |
| Seeds 2, 3, 4, 5 at `--scale 3` | 4 × 9,300 = 37,200 | 0 |
| **Total** | **40,300** | **0** |

| Suite (default run) | Cases | What it checks |
|---|---|---|
| units | 1,000 | values written in many styles and units are read and compared correctly (65 kA = 65,000 A) |
| quotes | 1,000 | real quotes are verified; changed digits, made-up sentences and wrong pages are caught |
| money | 500 | prices written in many formats |
| weeks | 300 | lead-time phrases such as "10-12 weeks" |
| leadtime | 300 | P10 ≤ P50 ≤ P90, and the same input always gives the same forecast |

**Does it catch real bugs?** We broke the code on purpose four times and ran it again. Every planted bug failed the
stress test:

| Planted bug | Failing cases |
|---|---|
| quote check accepts any quote | 258 |
| wrong kA multiplier | 15 |
| a comparison flipped | 3 |
| money decimal parsed wrongly | 1 |

Accuracy against hand-labelled gold answers (uses the real model):

```powershell
python eval/run_compliance_eval.py
```

Reports status accuracy, problem recall/precision, false approvals, caught hallucinations, cost and latency.

### Results on the real model (Claude Opus 5.5, effort high, 2026-11-26, Project Alpha dev set)

| Metric | Compliance (63 spec paragraphs × 3 vendors) |
|---|---|
| Status accuracy | **93.7%** (59/63) on the original hand labels |
| Problem recall (deviations/missing caught) | **100%** |
| Problem precision | **100%** |
| False approvals (a real problem marked "complies") | **0** |
| Evidence quotes failing verification | 0 of 87 |

All 4 misses were the safe kind: `needs_review` where the label said `complies`. One was a bug in our
value-in-quote check for text values (fixed, with a regression test built from the model's exact output). Three
were real ambiguities in the documents, and the labels were widened to accept `needs_review`. The reason is
recorded in the gold file's `_revisions`.

| Full chain (compliance → bid leveling → gold) | Result |
|---|---|
| Checks passed | **15/15** |
| Leveled totals | all 3 exact to the dollar ($1,184,500 / $1,100,400 / $1,074,000) |
| Award | correct: Westmark (conditional), runner-up Northbridge, Calder excluded despite lowest base bid |

These numbers are on the development set the prompts were built against.

### Held-out results (Project Beta, first run, frozen code, 2026-11-29)

A different package (26 32 13 diesel engine generator) with three new fictional vendors, written in new styles
(dotted lists, prose, tables) and units (kWe, MW, dBA, deg C, hours). Gold answers and code were frozen before the
run (code SHA-256 `a4b6cd0389d70f15`). See [DATA.md](DATA.md).

| Metric | Compliance (54 spec paragraphs × 3 vendors) |
|---|---|
| Status accuracy | **100%** (54/54) |
| Problem recall / precision | **100% / 100%** |
| False approvals | **0** |
| Evidence quotes failing verification | 0 of 87 |
| Cost / LLM time | $0.44 / 137 s |

| Full chain (compliance → leveling → gold) | Result |
|---|---|
| Checks passed | **12/14** |
| Award | **correct**: Brightwater at $1,352,800 (exact), conditional on pricing the Modbus gateway |
| Lowest base bid (Kestrel) | correctly excluded; leveled $1,313,700 vs $1,314,700 expected |
| The 2 failures | Harrowgate got **no leveled total**, so there was no runner-up |
| Cost / LLM time | $0.56 / 169 s |

**Why the 2 failures happened, and what changed.** Harrowgate's bid is a dot-leader price list
(`Startup and commissioning ...... $18,000`). The model quoted only the label, and the anti-hallucination rule
("an amount counts only if it is inside the verified quote") correctly refused every Harrowgate price. It failed
safely: no total, sent to a person, nothing invented. The fix (made after the run, with regression tests from these
exact documents): if the quote is verified and the amount is **on the same document line**, accept it and cite the
whole line. A label paired with a wrong amount is still rejected.

**A prediction we wrote down before the run.** The unit parser did not know "dBA", so in "75 dBA at 7 m" it would
compare the distance. That did not bite: the model extracted the value as "75 dBA", the numeric check was skipped,
and the model's correct verdict stood. The parser now knows dBA anyway.

### Held-out re-run after the fix (Project Beta, 2026-11-29)

Reported separately from the first run above; it does not replace it.

| | First run (frozen code) | After the fix |
|---|---|---|
| Compliance accuracy | 100% (54/54) | 100% (54/54) |
| False approvals | 0 | 0 |
| Full-chain checks | 12/14 | **14/14** |
| Harrowgate leveled total | none (prices rejected) | **$1,440,000** (exact) |
| Kestrel / Brightwater leveled totals | $1,313,700 / $1,352,800 | **$1,314,700 / $1,352,800** (both exact) |
| Award / runner-up | Brightwater / none | **Brightwater / Harrowgate (+$87,200)** |
| Cost (compliance + chain) | $0.44 + $0.56 | $0.42 + $0.62 |

Raw outputs: `eval/results/beta_run1_frozen_*.txt` and `eval/results/beta_run2_postfix_*.txt`.

### Local model on a 4 GB laptop GPU (Project Beta, 2026-12-07)

The same Beta gold answers, scored in private mode with `.\run_private.ps1 -Eval -Set beta -Ctx 12288`: `qwen3:4b` on
Ollama, an NVIDIA RTX 3050 Laptop GPU (4 GB), every outside connection blocked.

| | Cloud (`claude-opus-5-5`) | Local (`qwen3:4b`, 4 GB GPU) |
|---|---|---|
| Status accuracy | **100%** (54/54) | 0% (0/54) |
| False approvals | 0 | **0** |
| Evidence quotes failing verification | 0 of 83 | 31 of 48 (all caught) |
| LLM time | 132 s | 15,327 s (4 h 15 min) |
| Cost | $0.42 | $0 |

The small model did not fit on the GPU (about 2.3 GB on the GPU, the rest on the CPU, about 4 to 5 tokens a second)
and repeated itself until its output was cut off. 31 of its 48 quotes were not in the documents. The checking code
rejected them, and the requirements built on them, so every paragraph came back as not extracted. Nothing was
marked "complies" without proof. The result shows the checks hold with a weak model; it also shows that a 4 GB GPU
is not enough for this job. Use `qwen3:8b` or larger on a GPU that holds the whole model (8 GB or more).

Raw output: `eval/results/local_beta_qwen3_4b_compliance.txt`.

### Real public documents (practice set: switchboards, 2026-12-07)

Alpha and Beta are documents we wrote, so their scores show the pipeline works as designed, not how it does on real
paperwork. This set uses only public documents nobody on the team wrote:

| Role | Document | Pages used |
|---|---|---|
| Spec | University of Houston master spec, Section 26 24 13 Low Voltage Switchboards (rev. 2018-01-29) | 1-8 |
| Seller 1 | Eaton Consulting Application Guide, Tab 21 Switchboards (Pow-R-Line C), April 2018 | 1-17 |
| Seller 2 | Siemens Canada catalogue, Section 11 Switchboards (Sentron SMP) | 7-14 |
| Seller 3 | Square D QED family of switchboards brochure (2019) | 1-13 |

The PDFs are not in this repository; `python eval/fetch_real_docs.py` downloads them and checks each SHA-256 against
`data/real/sources.json`. A catalogue stands in for a submittal, so this is harder than a real project: catalogues
describe a product line and options, not one configured board. Run it with `.\run_eval.ps1 -Set real_swbd`.

**Labels.** 14 spec paragraphs × 3 sellers = 42, written from the PDFs before any run and reviewed by the team
(`eval/gold/real_swbd_compliance.json`, with the rules). Only Part 2 products paragraphs and 1.3.A, 1.4.A-C are
scored: a catalogue cannot answer submittal, delivery or installation paragraphs. Planted by the real documents,
not by us: the Siemens pages are CSA certified (the spec needs a UL 891 service-entrance label), front-access only
(the spec needs front and rear access), and offer no bolted pressure switches.

**This is a practice set, not a blind one.** We ran it, fixed general bugs it exposed, and ran it again. Every run is
reported as scored:

| | Run 1 | Run 2 | Run 3 |
|---|---|---|---|
| Labels | as written | 3 corrected (below) | same as run 2 |
| Status accuracy | 57.1% (24/42) | 61.9% (26/42) | 59.5% (25/42) |
| Problem recall | 95.2% | 100% | **100%** |
| Problem precision | 54.5% | 58.3% | 60.0% |
| **False approvals** | **1** | **0** | **0** |
| Evidence quotes failing verification | 0 of 123 | 0 of 170 | 0 of 168 |
| Spec requirements dropped (quote not found) | 2 | 3 | **0** of 148 |
| Cost / LLM time | $1.95 / 767 s | $2.40 / 712 s | $2.41 / 711 s |

**What each run found, and what changed:**

- **Run 1: one false approval.** Paragraph 1.3.A lists 11 standards; extraction kept only NEMA AB-1. Square D lists
  AB 1, so the paragraph came out "complies", although Square D never names ANSI C37.20, NEMA SG-5 and four
  others. Fix: every item of a list becomes its own requirement. Run 1 also dropped two spec requirements safely: the
  PDF splits "cross-sectional" and "quick-break" at a line break, and the matcher removed the real hyphen. Fix: a
  hyphen at a line break is now tried both as a real hyphen and as a soft one.
- **Label corrections after run 1.** Run 1 called three paragraphs "deviates" with quoted evidence. We checked each
  against the PDF by hand and the model was right; our labels were too lenient: Eaton's ground-fault time only goes
  to 0.5 s (the spec asks for up to 60 cycles), Siemens SMP takes cable entry only (no busway stubs), and its
  bus-links sit at the top or bottom, not at the back. The old label, new label and evidence are recorded in the
  label file. Run 1 stays scored against the original labels.
- **Run 2: the list fix went too far.** "Produced by one of the following" four manufacturers was split into four
  requirements, so Eaton passed as Cutler-Hammer but was "missing" GE, Square D and Siemens. Three requirements
  were also dropped because they run from the foot of one page to the top of the next. Fixes: a choice list stays one
  requirement (operator `in`), and a quote may span two pages once the running header and footer are taken out.
- **Run 3: both fixes held.** All 148 spec requirements verified, the manufacturer paragraph passed, no false
  approvals, every real problem caught.

**Where the remaining gap is.** 15 of the 17 mismatches in run 3 are one disagreement. Each UH paragraph packs 8 to 12
details (the bolted pressure switch paragraph alone asks for a fuse interlock, three padlocks, arc chambers, a
blown-fuse light and more). A catalogue states the headline and not the details, so Procura marks the unstated
details "missing"; our labels accepted "needs review" or "complies" when the headline was met. A buyer asks the
seller either way. The model also varies between runs of the same code: two paragraphs changed answer between runs
2 and 3, so read a single run as ±2 to 3 points.

**What this set does not show.** It is the set the fixes were made on, so it is not a fair accuracy estimate. That is
the job of the blind set (`real_gen`: Chicago Public Schools 26 32 13 Engine Generators against Cummins, Generac and
Kohler spec sheets), below. The list and page-break changes also
came after the Alpha and Beta runs above; those numbers are from the earlier code.

Raw outputs: `eval/results/real_swbd_compliance_20261207_1622.txt` (run 1), `..._1650.txt` (run 2),
`..._1755.txt` (run 3).

**Checked afterwards, free, from run 3's saved outputs.** Spec coverage: 89 of 96 normative paragraphs have a
requirement; the 7 others are named (for example 1.2.A "provide switchboard work as shown", 2.1.A "manufacturer's
standard materials", two sub-items of the ground-fault test paragraph). 15 Part 3 installation paragraphs are counted
separately. Independent re-check: every verified quote in the four saved results confirmed (147 + 203 + 204 +
174, counted per result), 0 disagreements. Both now run inside
the evaluation, so the next run prints them.

### Blind result on real public documents (generators, 2026-12-07)

The test that counts: documents and labels the code was never tuned on, scored once, published as scored.

| Role | Document |
|---|---|
| Spec | Chicago Public Schools master spec, Section 26 32 13 Engine Generators (pages 5-17 of 29, which hold every scored paragraph) |
| Seller 1 | Cummins Centum QSK38 C1500D6E spec sheet (4 pages) |
| Seller 2 | Generac SD1500 industrial diesel spec sheet (6 pages) |
| Seller 3 | Kohler KD2000-F spec sheet (5 pages) |

**How it was kept blind.** 23 paragraphs × 3 sellers = 69 labels were written from the PDFs before any run, with a
stricter rule than the practice set (a paragraph only partly stated on the sheet is "missing" or "needs review",
never "complies"), and approved by the project author. The code, labels, document list and model settings were then
frozen: `eval/gold/real_gen_compliance_freeze.json` holds their git hashes, and the evaluation refuses to run if
anything differs. The first freeze (Opus 5.5, full 29-page spec) was never run: a size check showed it would give
about 600 requirements, run past that code's output limit and cost more than the remaining budget. Before any run it
was re-frozen with batched checking, a hard spending cap, spec pages 5-17 and the cheapest model, Haiku 5.5. The
history is recorded in the freeze file. Planted by the real documents, not by us: the Kohler sheet is a 50 Hz,
1500 rpm set (the spec needs 60 Hz, 1800 rpm), Kohler is listed in the spec only for gas sets, and no seller's
standard warranty reaches the five years asked for.

| Metric | Procura (Haiku 5.5) | "Needs review" on everything |
|---|---|---|
| Status accuracy | **94.2%** (65/69) | 66.7% (46/69) |
| Problem recall | **97.5%** (39/40) | 100% |
| Problem precision | **96.3%** | none (never says what is wrong) |
| **False approvals** | **1** | 0 |
| Evidence quotes failing verification | 5 of 372 (caught, not trusted) | |
| Independent quote re-check | 2,522 of 2,522 confirmed | |
| Spec coverage | 205 of 214 normative paragraphs; 9 named for review | |
| Cost / LLM time | **$0.18 / 1,135 s** (16 calls) | |

The second column is why the baseline matters: with strict labels, a tool that flags everything is right two times
in three and never approves wrongly, but it tells the buyer nothing. Procura's lead over it is the useful part: it
says which paragraphs are met, which are not, and why, with a checked quote each time. It caught all three Kohler
deviations and the warranty shortfall for every seller.

**The 4 mismatches, as found:**

- **False approval: Generac 2.04.B.1** ("Brushless; provide PMG excitation"). The sheet says permanent magnet
  excitation but never "brushless"; the model checked the PMG half and passed it. Low stakes (PMG alternators are
  brushless in practice), but by the rule it is a detail the sheet does not state.
- **Generac 2.03.B.6 and Kohler 2.03.D.1: the code was too strict.** The model was right (piston speed 2,126 under
  2,250 fpm; 24 V negative ground), but it wrote the value in a different form from the quote ("2,126 ft/min (648
  m/min)" against "Piston Speed ft/min (m/min) 2,126 (648)"), so the value-in-quote check sent both to a person. Safe
  direction. **Fixed after the run** (not in the frozen code; the score above stays as scored): a spec-sheet table
  prints the unit in the header and the number alone, so the check now also accepts the value's number when it stands
  alone in the quote and the quote names a unit of the same kind ("Volts", "ft/min"). A number that carries a
  different unit still fails ("100 kA" never matches "100 A"). The same run showed "ft/min" was read as feet; per-minute
  and per-second units are now speeds. Both cases are tests in `tests/test_compliance.py`.
- **Cummins 2.02.V.1: our label was looser than our own rule.** The paragraph also asks for the factory emissions
  certificate with the submittal; the sheet states EPA Tier 2 certification but does not include the certificate, so
  the model said "missing". Under the strict rule that is right. The label stays as written; the score stays as
  scored.

**What this does not show.** One run, one model (the cheapest), three sellers, 69 labels written by one team: read it
as ±3 to 4 points. An Opus run on the same frozen labels can be added later without touching anything else.

Raw output: `eval/results/real_gen_compliance_20261207_1908.txt`.

### Blind results on real public documents (transformers and UPS, 2026-12-07)

Two more blind sets, made the same way: labels drafted from the PDFs before any run, approved by the project author,
code and settings frozen (`eval/gold/real_xfmr_compliance_freeze.json`, `real_ups_compliance_freeze.json`, both at
commit f5f4d6d), scored once on Haiku 5.5, published as scored. Two sellers per set, not three: the third planned
sheet could not be fetched (one host was unreachable, one refuses automated downloads).

| Set | Spec (Chicago Public Schools) | Sellers |
|---|---|---|
| `real_xfmr` | 26 22 00 Low-Voltage Transformers, pages 4-5 | Jefferson Electric ventilated catalogue section; Siemens Canada dry-type brochure |
| `real_ups` | 26 33 53 Static UPS, pages 6-9 | Eaton 93PM brochure; Schneider Galaxy VS technical specifications, pages 27-43 |

Planted by the real documents: both transformer catalogues list a 150 °C rise against the 115 °C asked for, and
Jefferson's standard windings are aluminium against copper; both UPS sheets give under 5% output distortion on
non-linear loads against 2.5%. The Schneider PDF has no spaces between words in its text layer
("Overloadcapacity150%for1minute"), kept as it is.

| Metric | Transformers | UPS | Generators (above) |
|---|---|---|---|
| Paragraphs scored | 36 | 60 | 69 |
| Status accuracy | **80.6%** (29/36) | **80.0%** (48/60) | 94.2% |
| Problem recall | 96.7% | 97.4% | 97.5% |
| Problem precision | 96.0% | 89.5% | 96.3% |
| **False approvals** | **1** | **1** | 1 |
| Evidence quotes failing verification | 0 of 60 | 2 of 65 | 5 of 372 |
| Independent quote re-check | 328 of 328 confirmed | 518 of 518 confirmed | 2,522 of 2,522 |
| Cost / LLM time | $0.03 / 189 s (3 calls) | $0.06 / 348 s (5 calls) | $0.18 / 1,135 s |

All planted problems above were caught. The new sets are harder than the generator set, and they show where Procura
is weak:

- **False approvals.** Jefferson 3.03.I.2: "Wall brackets available for units up to 75 kVA" was read as standard
  wall mounting; an option is not a standard feature. Galaxy VS 3.03.I: the spec's power factor "over full range of
  loads" was passed on a load power factor range (0.7 leading to 0.7 lagging); the input power factor is only stated
  above 25% load.
- **Wrong "deviates" on ranges and ratings (the safe direction, but stated with high confidence).** A wider input
  voltage window (Eaton +10%/-15%, Galaxy VS 408-552 V) against "plus or minus 10 percent" was called a deviation,
  though it covers the required window. A NEMA 3R enclosure against "indoor: Type 2" was called a deviation, though
  3R exceeds Type 2. Both are comparisons code can do (tolerance windows, enclosure type order) rather than leave to
  the model.
- **Too cautious on the spaceless Schneider text.** Several values the sheet does state (±1% regulation, 150% for one
  minute, 125% for ten minutes) went to "needs review", and one row of the efficiency table was not found.
- **Label calls.** Siemens 3.02.A: the model said NEMA ST 20 is not named, which is true; the label had accepted
  "complies or needs review". The score stays as scored.

**What this does not show.** One run each, the cheapest model, two sellers per set: read both as ±6 to 7 points.
Raw outputs: `eval/results/real_xfmr_compliance_20261207_2027.txt`, `eval/results/real_ups_compliance_20261207_2040.txt`.

**Fixed after the runs** (not in the frozen code; the scores above stay as scored). `procura/checks.py`, tested in
`tests/test_checks.py` with the cases these runs got wrong:
- **Tolerance windows are compared by code.** An input range the equipment must accept is met by a wider one
  (+10%/-15% covers ±10%; 40-70 Hz covers 60 Hz ± 3 Hz); a regulation or distortion limit is met by a narrower one.
  When the code and the model disagree, the finding goes to a person, as for every other code check. A "deviates" on
  a window the code cannot line up (±10% against 408-552 V, no nominal voltage) is not trusted either.
- **NEMA enclosure types are ranked by the protection they give** (NEMA 250): 3R meets Type 2, 4 does not meet 4X,
  3R does not meet 12.
- **"Available", "optional", "upon request" is an option, not a standard feature:** a "complies" resting on such a
  quote goes to a person.
- **Three evaluation rules added to the prompt:** options are not standard; "over the full range" must be stated for
  the whole range; copy quotes as the text reads even when words run together.
- **Spec coverage reads the PART title.** Chicago Public Schools numbers Products as PART 3, which the counter took for
  Execution, so it printed "0 of 0" for the transformer spec; it now finds 38 of 45 normative paragraphs covered and
  names the 7 others (the manufacturer list and 3.03.B).

Replaying the saved findings of the three blind runs through the new code checks, free and after the fact (the same
model answers, so this measures only the code; the prompt rules need a new run): transformers 29 → 32 of 36, false
approvals 1 → 0; UPS 48 → 51 of 60, false approvals still 1 (the power-factor case, which only the prompt rule
addresses); generators unchanged at 65 of 69. These are not blind scores; a new blind set is the honest test.

### Confidence calibration (2026-12-07)

When Procura says 96%, is it right 96% of the time? `eval/calibration.py` checks every labelled real-model run in the
log against the hand labels, one scored paragraph per seller, with no model calls. The records are committed
(`eval/calibration_data.jsonl`, 663 paragraphs), so the report re-runs from a clean checkout. The full report is in
`eval/results/calibration.txt`.

The old table (0.95 / 0.92 / 0.80 / 0.70) was too modest: decided answers stated about 78% and were right about 98%.
The new values were fitted on the **development** runs only:
- Project Alpha, the real switchboard practice set, and Project Beta's later runs
- each set weighted equally, and pulled part of the way back toward the old values

They were then judged on the **held-out** runs: Beta's first frozen run and the blind generator set.

| Decided answers (not needs_review) | n | Right | Stated, old table | Error, old | Stated, new table | Error, new |
|---|---|---|---|---|---|---|
| Held out | 101 | 98.0% | 77.9% | 20.1 points | 92.3% | **5.7 points** |
| Development | 498 | 90.6% | 79.4% | 16.2 points | 93.0% | 7.4 points |

Every new value stays on the same side of the 0.6 hand-off line as before, so exactly the same findings go to a
person. Only the number shown changes.

**Update after the transformer and UPS blind sets.** Both were run on code that already had the new table, so they
are a fresh held-out test of it, and it did worse there. Their 18 decided answers stated at 96% were right only 11
times (the wrong range and enclosure "deviates" above). With them, the held-out set is 171 decided answers, right
93.0%, stated 89.3%, calibration error **8.7 points** (it was 5.7 on the first held-out runs). Of 23 held-out wrong
answers, 15 were handed to a person; 3 false approvals were not. The table is not refitted on these runs: they stay
held out for the next change.

What matters more than the number is whether the errors reach a person. Across all cloud runs, 50 of 54 wrong
answers were handed to a person. Answers not handed off were right 99.3% (development) and 98.9% (held out) of the
time. Four errors went through without a hand-off. Two were false approvals: Generac's "brushless" in the blind set,
and one in the practice set. The other two said "missing" where the label accepts the detail (the safe direction).

The weak spot is `missing` on real documents. On the switchboard practice set, "missing" was right only 47.7% of the
time: the model often called a detail missing when the label said it was there, or that a person must check.
Calibrated on its own, that set gets worse (error 20.0 → 25.4 points). Nearly all of those answers were handed to a
person, which is why they cost review time rather than wrong approvals. Pre-qualification has no labelled runs yet,
so its table is unchanged.

```powershell
python eval/calibration.py
```

(`--collect` rebuilds the records from your own `runs/` folder.)

## Models, cost, latency

| Setting | Default |
|---|---|
| Model | `claude-opus-5-5` (override with `PROCURA_MODEL`, e.g. `claude-sonnet-5-5`) |
| Effort | `high` (override with `PROCURA_EFFORT`) |
| Calls per vendor | compliance: 1 (+1 per spec for extraction, reused across vendors); leveling: 1 per bid |
| Compliance, 3 vendors (4 calls) | **$0.45, 138 s** total LLM time, about $0.15 / 45 s per vendor (measured 2026-11-26) |
| Full chain: compliance + leveling, 3 vendors (7 calls) | **$0.66, 201 s** (Alpha, 2026-11-26); **$0.56, 169 s** (Beta, 2026-11-29) |
| Compliance on real catalogues: 8-page spec + 3 sellers, 38 catalogue pages (4 calls) | **$1.95 to $2.41, 711 to 767 s** (3 runs, 2026-12-07) |
| Same on Haiku 5.5 (`PROCURA_MODEL=claude-haiku-5-5`): 13-page spec + 3 sellers, 15 pages (16 calls) | **$0.18, 1,135 s** (blind generator run, 2026-12-07) |
| Haiku 5.5, small spec section + 2 seller sheets (3 to 5 calls) | **$0.03 to $0.06, 3 to 6 min** (blind transformer and UPS runs, 2026-12-07) |
| Spending cap | `PROCURA_MAX_COST_USD=1.00` stops before any call that could take the run past $1.00 |
| Pre-qualification, 3 sellers (3 calls) | **$0.18, 56 s** total, about $0.06 / 19 s per seller (measured 2026-12-05) |
| Lead time + delivery risk | no model; $0; under 2 s for the whole project (measured offline) |
| Interface checks (1 call per package) | not measured yet; estimate under $0.05 and about 15 s per package for a few pages of data sheet. Re-checking saved ratings (`--ratings`): no model, $0 |
| Spec coverage, independent quote re-check | no model; $0; under 2 s |
| Equivalent products, 3 candidates (about 9 calls) | estimate about $0.50 and 2 to 3 minutes; plus $0.01 per web search when searching the web. `record_discovery.ps1` measures it |
| New suppliers (2 calls) | estimate about $0.10 and under a minute; plus $0.01 per web search |
| Private deployment | open-weight model on your own hardware: $0 per run. Measured: `qwen3:4b` on a 4 GB laptop GPU took 4 h 15 min for Beta compliance and scored 0/54 (0 false approvals); use 8B or larger on 8 GB or more |

Prices used for cost tracking: Opus 5.5 $4 / $20 per 1M input/output tokens; Sonnet 5.5 $2 / $10; Haiku 5.5 $0.10 / $0.50; web search $10
per 1,000 searches. Local models cost nothing per run.

### Other model providers (OpenAI-compatible)

Procura can also run on any server that speaks the OpenAI chat-completions API: OpenAI, Azure OpenAI, or a model you
host yourself with vLLM, LM Studio or llama.cpp. No extra library is needed.

```powershell
$env:PROCURA_BACKEND = "openai"
```

```powershell
$env:PROCURA_OPENAI_BASE_URL = "http://10.0.0.5:8000/v1"
```

```powershell
$env:PROCURA_OPENAI_MODEL = "Qwen/Qwen3-32B"
```

- **Key:** `PROCURA_OPENAI_API_KEY` (or `OPENAI_API_KEY`). It can stay empty for a server on your own network.
- **Cost:** `PROCURA_PRICE_IN` and `PROCURA_PRICE_OUT` (USD per 1M tokens) turn on cost reporting and the
  `PROCURA_MAX_COST_USD` cap. Without them the cost shows as $0 and a cap refuses to run.
- **Structured output:** asked for with a JSON schema. A server that does not take schemas gets the schema in the
  prompt instead, and Procura remembers that for the rest of the run. Every reply is checked against the schema,
  with one repair turn.
- **Offline:** with `PROCURA_OFFLINE=1`, a server on this machine or your private network is allowed, and every other
  connection is blocked.

The model only reads; the code still checks every quote, number and unit. A weaker model gets more quotes rejected
and more findings handed to a person, never fewer. It has not been scored on the labelled sets yet:
`python eval/run_compliance_eval.py` scores it on the same labels, so you can see its accuracy before trusting it.

## Data

See [DATA.md](DATA.md). The demo projects (Alpha, Beta) are synthetic, and their vendors are fictional and labelled
as such. The real-document evaluation uses public PDFs that are downloaded and hash-checked, not stored here.

## Layout

```
procura/
  schemas.py        shared data formats (Envelope, Source, Requirement, findings)
  ingest.py         PDF / Markdown → page-tagged documents
  grounding.py      verbatim-quote verification (anti-hallucination)
  coverage.py       spec coverage: every paragraph matched to a requirement or named for review
  units.py          unit normalization + numeric comparison
  llm.py            model structured-output wrapper (cloud or local open-weight), usage + cost tracking
  web.py            discovery search: web search + fenced page fetcher, or the local library
  offline.py        offline mode: blocks every connection that is not to this machine
  specialists/      one module per specialist
  api.py            entry points shared by CLI and MCP
  server.py         MCP server
  runlog.py         append-only action log
  reviews.py        named reviewer decisions on a run, and the Excel export
  revisions.py      resubmittal compare: per-requirement changes, document diff, substitutions, carried sign-offs
  xlsx.py           small .xlsx writer (no dependency)
  ui/               demo web UI (server.py, uploads.py + static/ page, no build step)
demo/               project definition + recorded real-model run for replay
data/project_alpha/ synthetic spec + 3 vendor submittals, bids and company papers (prequal/)
data/reference/     lead-time history, approval cycles, default pre-qualification criteria
data/interfaces_example/ synthetic transformer, switchboard, generator and transfer switch data sheets
data/library/       sample data sheets and supplier pages (invented) searched by discovery offline
eval/               gold labels, eval runners, stress test, independent quote re-check, confidence calibration
Dockerfile, compose.yaml  container for the UI, CLI and MCP server
tests/              offline tests
```

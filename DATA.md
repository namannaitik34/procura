# Data

No confidential client data is used. Everything in `data/` was written by the team for this project, except the
real public documents listed in `data/real/sources.json` (see the last section), which are downloaded, not stored.

## Project Alpha (development set)

| File | What it is | How it was made |
|---|---|---|
| `spec/262413_switchboards.md` | Spec section 26 24 13 Switchboards for a fictional data hall | Written by the team in standard CSI MasterFormat three-part layout. Ratings and references (UL 891, NEMA PB 2, NEC 240.87, ICC-ES AC156, UL 1449, ANSI C12.20) are real public standards used the way public-agency specs use them. |
| `submittals/vendor_a_northbridge.md` | Submittal that meets the spec | Written by the team. Vendor and product line are **fictional**. |
| `submittals/vendor_b_calder.md` | Submittal with seeded deviations (50 kA vs 65 kA, aluminum bus, 92 in height, 12-month warranty, Class 0.5 meter, 160 kA SPD, LSI vs LSIG trip, seismic cert "available upon request") | Written by the team. **Fictional** vendor. |
| `submittals/vendor_c_westmark.md` | Mostly compliant submittal with traps: rating written as "65,000 A" (must normalize to 65 kA), missing arc-energy-reduction switch, Class 0.5 meter, vague warranty | Written by the team. **Fictional** vendor. |
| `submittals/revisions/vendor_b_calder_rev_b.md` | Calder's resubmittal (revision B) for the revision-compare example: 65 kA fully rated and copper bus fixed, seismic certificate attached, arc-energy-reduction switch line dropped, main breaker changed to an insulated-case breaker with a new catalogue number (a planted substitution) | Written by the team. **Fictional** vendor. |

| `bids/scope_checklist.json` | Leveling checklist (S1-S7) with estimator allowances | Written by the team. Allowances are **synthetic** estimates, labelled as such, used only as the second-choice plug. |
| `bids/bid_vendor_a_northbridge.md` | Fully itemized bid, firm price | Written by the team. Trap: "offloading by others" buried in freight line and exclusions. |
| `bids/bid_vendor_b_calder.md` | Lowest base bid | Written by the team. Traps: FOB factory (freight excluded), startup/training by others, no spares, metals escalation clause, 30-day validity, 30% with order, copper bus only as a priced option. |
| `bids/bid_vendor_c_westmark.md` | Middle bid | Written by the team. Traps: stated total is $10,000 less than its own line items; spares excluded; arc energy reduction switches "available as an adder" with no price. |

| `schedule.csv` | Install activities with equipment tags, start dates and total float | Written by the team. Trap: ATS written "ATS 1" and has no procurement record. |
| `procurement_log.csv` | PO and submittal status per tag, with quoted lead times | Written by the team; vendors are fictional IDs. Traps: transformer submittal "revise_resubmit" (clock not started), switchboard PO not placed, PDU-3 with no schedule activity and no history category. |

| `prequal/prequal_vendor_a_northbridge.md` | Company papers that pass every criterion | Written by the team. **Fictional** vendor, insurer and surety. The EMR appears in two documents that agree. |
| `prequal/prequal_vendor_b_calder.md` | Company papers that fail | Written by the team. Traps: $1,000,000 liability limit (needs $2,000,000), $750,000 bonding against a $1.1M leveled bid, questionnaire EMR 0.86 vs carrier letter 1.24, 2 similar projects, financials "available upon request". |
| `prequal/prequal_vendor_c_westmark.md` | Company papers of the recommended award | Written by the team. Traps: insurance certificate lapses 03/31/2027, before the cover must last (2027-12-31); no TRIR stated. |

## Discovery library (`data/library/`)

Searched by the two discovery specialists in offline / private mode and in the demo. Every company, product and
website is **invented** (websites use the reserved `.example` domain).

| File | What it is | Trap |
|---|---|---|
| `products/harlow_hx_switchboard.md` | Data sheet that meets every product line of spec 26 24 13 | none: the expected "likely equivalent" |
| `products/kestrel_ks1.md` | Data sheet that meets the ratings | silent on seismic certification and the arc energy reduction switch: "unconfirmed" |
| `products/danforth_dps4000.md` | Catalogue page | 50 kA series rated, aluminum bus, 92 in high, rear access: "falls short" |
| `products/westmark_wsb4000.md` | The late product's own data sheet | must be left out as the unavailable maker |
| `products/brightline_cable_tray.md` | Cable tray page that mentions switchboards | not a switchboard data sheet: must be skipped |
| `vendors/lone_star_electrical_directory.md` | Supplier directory | lists a current bidder (to leave out) and a lighting distributor (wrong trade) |
| `vendors/gulf_coast_ema_members.md` | Association member list | state written "TX"; an installer without UL 891 |
| `vendors/pecos_switchgear_about.md` | Company page | the same company as in the member list: must be merged, not counted twice |

## Interface-check example (`data/interfaces_example/`)

Synthetic, written for this project. Four one-page data sheets from fictional sellers: a 2500 kVA 13.8 kV to
480Y/277 V transformer (T-1), a 4000 A 65 kA switchboard (MSB-1), a 2000 kW standby generator (G-1) and a 2600 A
transfer switch (ATS-1). `project.json` says which feeds which. `ratings.json` holds their ratings written by hand,
so the check runs with no model; every quote in it is re-checked against the four files in CI. The transfer switch
is planted too small for the generator (2600 A against 3,007 A).

## Reference tables (`data/reference/`)

| File | What it is |
|---|---|
| `lead_time_history.csv` | Past orders: category, quoted weeks, actual weeks |
| `submittal_cycles.csv` | Weeks from submittal to approval, by category |
| `prequal_criteria.json` | Default supplier pre-qualification criteria (licence, insurance limits and dates, bonding vs bid, EMR, TRIR, experience, financials, debarment). Typical industry thresholds chosen by the team; copy and edit per project. |

**Both are SYNTHETIC samples made by the team** to show the method. Every row says so in its `source` column. The
forecasts are only as good as this history. Before using it for real, replace it with the company's own past POs
(quoted vs actual delivery), or with published observations cited in the `source` column. The code needs no
changes for that.

Page breaks are marked `=== PAGE n ===` so citations have page numbers. Real PDFs work too (`.pdf` is supported).

## Gold labels

`eval/gold/project_alpha_compliance.json` holds the expected status per spec paragraph per vendor, labelled by hand.
Genuinely ambiguous items accept more than one status (for example "missing" or "needs_review").

`eval/gold/project_alpha_bids.json` holds the hand-worked leveled total, award eligibility and must-flag risks per
vendor, plus the expected award. The arithmetic is written out in `tests/test_bid_leveling.py`.

## Project Beta (held-out set, `data/project_beta/`)

A different package: **26 32 13 Engine Generators** (2,000 kWe diesel standby set), with three new fictional vendors
(Harrowgate, Kestrel, Brightwater). The documents are written in different styles (dotted lists, prose, tables) and
use different units (kWe, MW, kVA, dBA, deg C, hours, gallons).

| File | Traps |
|---|---|
| `submittals/vendor_d_harrowgate.md` | Compliant except a 125 deg C alternator rise (spec: 105 max) |
| `submittals/vendor_e_kestrel.md` | Written as prose. Under-rated (1,750 kWe), 78 dBA, 18-hour tank, AREP not PMG, Modbus RTU not TCP, seismic "available upon request", 2-year warranty |
| `submittals/vendor_f_brightwater.md` | Rating stated as "2.0 MW" (must equal 2,000 kWe). Sound given at 1 m, not 7 m. BACnet only. 2-hour factory test (spec: 4) |
| `bids/bid_vendor_d_harrowgate.md` | First fill of fuel by others, hidden exclusions (fuel polishing, permits), 30-day validity, priced cure for the alternator |
| `bids/bid_vendor_e_kestrel.md` | Lowest bid, written as prose. FOB factory, load bank and fuel by others, engine surcharge clause, 30% with order |
| `bids/bid_vendor_f_brightwater.md` | Startup and load bank priced as one combined line (not a clean unit price), unpriced Modbus adder |
| `schedule.csv`, `procurement_log.csv` | Added 2026-12-07 for the demo's delivery-risk tab. Generators (GEN-B1) have zero float and an award still pending, so they are the item most likely late; the transformer, switchboard and UPS have fictional placed orders. Not part of the frozen held-out score. |
| `prequal/prequal_vendor_*.md` | Added 2026-12-07 for the demo's pre-qualification tab. **Fictional** company papers. Traps: Harrowgate's $1,250,000 single-project bonding is below its $1,440,000 leveled bid; Kestrel has $1,000,000 liability cover, TRIR 3.4, an EMR of 0.95 on its form but 1.08 in its carrier letter, insurance ending 12/31/2027 and financials "available upon request"; Brightwater passes. Not part of the frozen held-out score. |

**How it was kept honest:**
- Written on 2026-11-29, after the Alpha results, by the same author as the prompts. A set written by a teammate who
  never saw the prompts would be a stronger test.
- The gold answers (`eval/gold/project_beta_*.json`) were written and frozen **before** the first run.
- The code was frozen too: the SHA-256 of `procura/**/*.py` was `a4b6cd0389d70f15` at the first Beta run.
- **Weakness spotted before the run and deliberately left in:** the unit parser does not know "dBA", so in
  "75 dBA at 7 m" it compares the distance. The prediction is that the code will contradict a correct model verdict
  on Kestrel's 78 dBA and send it to a human. The first Beta score is reported with this weakness in place; fixes
  come after.
- **Outcome (first run, 2026-11-29):** compliance 54/54, full chain 12/14. The dBA prediction did not trigger (the
  model extracted "75 dBA" without the distance). The unexpected failure was the dot-leader price list in
  Harrowgate's bid. Both were fixed afterwards, with regression tests in `tests/test_beta_regressions.py`. The
  first-run numbers stay in the README as the held-out result.

## Real public documents (`data/real/`)

Used only for evaluation. The PDFs belong to their owners and are **not stored in this repository**:
`data/real/sources.json` lists each document's public link, page count and SHA-256, and `python
eval/fetch_real_docs.py` downloads them into `data/real/raw/` (git-ignored) and refuses a file whose hash changed.
Fetched 2026-12-07.

| Set | Role | Spec | Seller documents |
|---|---|---|---|
| `real_swbd` | Practice: run, fixed, re-run; every run reported | University of Houston 26 24 13 Low Voltage Switchboards | Eaton Pow-R-Line C consulting guide (distributor-hosted copy; Eaton's own server refused automated download), Siemens Canada catalogue section 11, Square D QED brochure (distributor-hosted copy) |
| `real_gen` | Blind: to be scored once, code frozen first | Chicago Public Schools 26 32 13 Engine Generators (2025) | Cummins Centum QSK38, Generac SD1500 and Kohler KD2000-F spec sheets, from the makers' own sites |

**Labels.** `eval/gold/real_swbd_compliance.json` was drafted from the PDFs before any run, reviewed by the team, and
corrected once after run 1 (three paragraphs; the old label, new label and PDF evidence are kept in the file under
`_label_review`). Its rules: *complies* when the pages state it as standard; *deviates* when they contradict it;
*missing* when they say nothing; *needs review* when it is only an option, partly stated, or depends on the
drawings. The blind set's labels are still to be written, by a person who has not seen any run on it.

**Known limits.** A catalogue is not a project submittal: it describes a product line and its options, so many
requirements can only be "needs review" or "missing". The Square D brochure's last page (a distributor's contact
page) is left out with a page range. The labels were drafted by the same team that wrote the prompts.


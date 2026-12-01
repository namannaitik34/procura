# Demo video script (target 4:30, hard limit 5:00)

**Before recording**
- Run `.\run_ui.ps1` and press Enter at the key prompt (no key needed). Open http://127.0.0.1:8765 (the home page).
- From the home page, **See the demo project** opens the app with the real Claude Opus 5.5 run from 2026-11-26 loaded:
  instant, free, the same every take. (Direct link: http://127.0.0.1:8765/app#demo.)
- Optional opening shot (10 s): scroll the home page past "Why Procura" to the comparison table.
- Browser at 100% zoom, 1920×1080, notifications off. Close other tabs.
- Record the screen plus voice. Captions help judges skim.

| Time | Screen | Say |
|---|---|---|
| 0:00–0:20 | Deck cover slide | “We’re [team]. Procura is four procurement specialists that a general agent like Amber calls over MCP. Each one does one job deeply, cites the page it read, and hands off to a person when it isn’t sure.” |
| 0:20–0:45 | Deck slide 2 (problem) | “Three jobs eat a procurement team’s week: checking submittals against the spec, leveling bids that never cover the same scope, and turning quoted lead times into real dates. A general agent can summarise these documents, but you can’t let it approve them unchecked.” |
| 0:45–1:05 | Deck slide 4 (model reads, code checks) | “The core idea: Claude reads and quotes, and code checks every quote, re-checks every number with units, and sets the confidence. The model never grades itself.” |
| 1:05–2:00 | UI, **Spec compliance** tab | Point at the matrix. “Requirements down the side, three vendors across.” Click Calder’s **short-circuit rating** cell. “The spec says 65 kA. Calder’s submittal says 50 kA. Here’s the spec quote, the submittal quote, and the numeric check, done by code.” Click the submittal source to open the document with the quote highlighted. Then click a Westmark cell that says **65,000 A**: “Same rating in different units; code normalizes it and it passes.” Finish on a **needs review** cell: “When evidence is weak, it says so and sends it to a person.” |
| 2:00–2:55 | UI, **Bid leveling** tab | “Calder is the lowest base bid at $962,000.” Point at the chart. “Once its missing freight, startup and spares are priced from what the other bidders charged, it levels to $1,100,400, and it’s ineligible because 50 kA can’t be cured.” Scroll to adjustments: “Every plug cites its basis. It also re-added Westmark’s lines and found they sum to $10,000 more than its total.” Point at the award: “Westmark, conditional on pricing the missing arc-energy-reduction switches. The award always needs a person’s sign-off.” |
| 2:55–3:45 | UI, **Delivery risk** tab | Point at the switchboard range bar against its need-by date. “This uses no model: 4,000 seeded Monte Carlo runs over facts the other agents verified. The switchboard has a 94% chance of being late. Fast-tracking the submittal takes it to 10% for free. Switching to Northbridge costs $110,500 and only gets to 48%.” Point at the transformer: “The transformer can’t be saved by procurement, so it escalates to the PM.” |
| 3:45–4:05 | UI, **Audit trail** tab | Open one envelope. “Every call is logged: model, tokens, cost, time, confidence, and why it wants a human. This is the same JSON Amber gets over MCP.” |
| 4:05–4:30 | Deck slide 7 (results) | “We built on one project and tested on a held-out one with new vendors, styles and units, with the gold answers and code frozen first. 100% compliance accuracy and zero false approvals. The full chain scored 12 of 14 on the first run, failing safe on a price format, and 14 of 14 after one fix. We report both. A full run costs about 66 cents. Thanks.” |

**Optional 15-second live shot** (only if time allows): run `python -m procura.server` in a terminal, or show the Claude Desktop MCP config from the README, to prove it’s callable as MCP.

**Check before uploading**
- Length under 5:00.
- No API key, terminal history or personal paths visible on screen.
- Team names in the opening line match the deck and the submission form.

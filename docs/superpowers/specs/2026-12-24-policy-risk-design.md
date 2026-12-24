# Laws and geopolitics in the fair value

**Goal.** The fair value takes in the laws, rules and presidential actions that change what a company
can sell, without anyone entering them by hand, and shows its working.

**AI only on request (2026-12-24, user's rule).** Collecting measures and moving their stages is free
and daily. Reading them takes Claude and Jev, so it happens only when someone presses "Analyze with
AI"; the readings are stored and every user sees the latest.

## What the evidence allows (checked 2026-12-24 on our own bars and filed revenue)

- On six export-control days (2022-09-01, 2022-10-07, 2023-10-17, 2024-12-02, 2025-04-16, 2026-12-22)
  the slope of a chip company's market-adjusted one-day return on its filed China share was -0.01 to
  -0.06, never significant. A country share is therefore NOT the revenue at risk. Only sales the law
  covers count, and that has to come from the company's own filing.
- The Caldara-Iacoviello country risk index for China (95 months) has no consistent sign against
  returns by China share. It is context; it never moves a number.
- GDELT's geopolitical clusters are too noisy to value anything on.

## Sources (official, free, no key)

- Bills: govinfo bulk listings and BILLSTATUS XML. Read once both chambers have passed the same text
  (no outstanding amendment, or an enrolled text). A lapsed bill is asked after for 60 more days.
- Rules, proposed rules, executive orders, proclamations: Federal Register API. A notice that asks for
  comments counts as a proposal.
- Country risk: Caldara and Iacoviello (2022), monthly.

## Pipeline (step 1 daily, `ingest:policy`; steps 2 to 4 on a press, `policy_job.assess`)

1. **Collect.** The stage comes from the official record, by code, never from a model. New documents are
   saved before any model sees them, so a failed run loses nothing.
2. **Screen** titles and abstracts (Opus 5.6, medium effort, batches of 60).
3. **Read** the text of what is left (Opus 5.6): mechanism, direction, countries, markets (our list),
   how much is new against existing law, and a verbatim quote.
   Checks: the quote is in the text; every country and market is one we know; Jev agrees (>= 0.5) with
   the one sentence about the quoted provision. It is not asked about the whole law from one passage:
   that rejected right readings. A law counts from the day the provision starts, read from its text, not
   from its signature. When a live bill's text changes, its reading stands until the new text is read. A failed check stores the event as rejected; it is never used.
4. **Assess** the company the press is for (if it has at least 3% of revenue in a covered country, and a
   market in common) against their open events, from the latest 10-K/10-Q passages (Opus 5.6): which
   share of sales in that country is lost, whether results or guidance already leave it out, and a
   verbatim quote. No quote, no number. On a later press it is read again only if it has filed
   or a measure that takes sales has changed, not for a new tariff.

## Revenue at risk

`country share (filed) x band (none 0, trace 0.02, small 0.1, some 0.3, most 0.7, all 1)`: size
**judged**. A percentage of revenue the company itself states is used instead: size **filed**. Code
checks that the figure is in the quoted sentence, is not just the country's whole share, and does not
exceed it.

Only measures that take sales away are sized: export controls, sanctions, price controls, sales bans.
Tariffs, taxes and capital rules are costs whose weight depends on margins and pass-through; they are
shown as costs and count for nothing.

## Valuation (`apply_policy`, equifolio-api)

- **In force, size filed**: the estimate and both ends fall by
  `r x (value + net debt per share) x (1 - asset weight)`.
- **Pending, or size judged**: only the low end falls. A model's judgment is a reason for caution, not
  a new estimate, and no probability is put on a signature.
- **Already in the figures**: the part of the last twelve months a measure already ran through is taken
  out; all of it when the company says results or guidance leave those sales out.
- **Named but not sized**: shown in view, no effect. **Helpful measures**: shown, never added.
- The loss stops at half the share value: beyond that a heavily indebted company's question is solvency.
- Events on the same country overlap: the largest counts, not the sum. All together at most 25%.
- Runs after guidance and deals, before the quality gates. The backtest carries no policies, so its
  results do not change.

## Pilot (2026-12-24, 60 largest exposed companies, nothing written to the database)

80 of 1,281 documents were live. No company states the size of a new measure's effect, so no estimate
moved. 20 judged sizes, 0.15% to 1.5% of revenue, lower a low end. The equipment makers (AMAT, LRCX,
KLAC: 27 to 35% of sales in China) name the pending export bill's subject as a risk without a size, so
they are shown, not counted.

## Limits, stated in the product

Judgement by a model, checked but not certain. Not backtestable as a rule: too few events. Foreign
governments' own measures and supply disruption (Taiwan) are not covered.

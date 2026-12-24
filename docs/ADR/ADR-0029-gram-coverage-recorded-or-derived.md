# ADR-0029: the gram index RECORDS the documents it does not hold, instead of re-deriving them on every short query

- **Status:** **Accepted** 2026-12-20 by the Forge cycle, under the same standing delegation
  [ADR-0025](ADR-0025-gram-index-layout.md) and [ADR-0028](ADR-0028-grams-delete-index.md) were
  accepted under ("decide ADRs yourself", revocable). The decision is taken and the evidence is
  committed here; **the schema change it authorises is the next increment, not this one** — the
  WORKLIST row asked for an ADR and a test *before* any code, and this is both.
  **LANDED 2026-12-22 — schema v4 is in the code, not only in this file.** `doc_gram_gap`,
  `GRAM_GAP_RECONCILE_SQL` and the six reconciled write paths ship in `src/lexora/catalog.py`;
  `_gram_uncovered()` reads the set and `_gram_uncovered_derived()` keeps the walk as the suite's
  oracle; a v3 catalog migrates on open and re-ingests nothing. `tests/test_gram_gap.py` (7 tests)
  holds the two arms together after every write path and proves the comparison can go red.
  `benchmarks/gram_coverage_probe.py` now aliases the shipped statements instead of copying them,
  so the artifact below still reproduces 60 / 270 / 990 and 16 / 46 / 54 against the code that runs.
- **Date:** 2026-12-20
- **Extends:** [ADR-0024](ADR-0024-tokenizer-recording.md) (the short-query path),
  [ADR-0025](ADR-0025-gram-index-layout.md) (the gram table), [ADR-0028](ADR-0028-grams-delete-index.md)
  (the same walk, costed for the first time)
- **Evidence:** `benchmarks/gram_coverage_probe.py` → `benchmarks/results-gram-coverage.json`
  (`coverage`); `tests/test_gram_coverage_probe.py` (the differential oracle and this file's
  claims gate)
- **Numbering:** ADR-0027 is reserved by the schema-v4 posting-list proposal in PR #68, so this
  decision takes the next free number rather than colliding with an open PR — the same rule
  ADR-0028 followed.

## Context

Before every short query, `_gram_uncovered()` answers one question: **which live trigram
documents hold no gram at all?** It is a set difference between `documents` and
`doc_grams(doc_id)`, and no index answers a difference — `doc_grams_by_doc` can only say "does
*this* document have grams", once per document. So the walk is the corpus.

ADR-0028 measured that walk and removed the half that bought nothing (a `COUNT(*)` of the same
rows, run first). What it left in place is the walk itself: **15.23 VM steps per live
document, on every short query**, which is 990 steps at 65 live documents. That is the price
the design pays, and the row that followed ADR-0028 asked the next question: is it the right
price, or should coverage be **recorded** rather than re-derived?

## What was measured

`measure_coverage_arms()` builds the real `Catalog` at the three sizes the lookup half already
uses (2 / 16 / 64 fillers + 1 target = 3 / 17 / 65 live documents, every document
trigram-tokenised) and costs both arms with SQLite's own instrument — a progress handler at
granularity 1, so `vm_steps` is work done, not wall time:

| live documents | gram rows | **derived** (ships) | **recorded** (candidate) | reconcile per write |
|---|---|---|---|---|
| 3 | 202 | 60 | 16 | 54 |
| 17 | 1,165 | 270 | 16 | 54 |
| 65 | 4,521 | **990** | **16** | 54 |

- Corpus grows **21.67×**; the derived walk grows **×16.5** with it; the recorded read grows
  **×1.00** — 16 steps at every size, because it seeks an exception set that is *empty* in an
  ordinary catalog.
- With exactly one document uncovered — the state the mechanism exists to find — the derived
  walk is 70 / 280 / 1,000 steps and the recorded read is **46** at all three sizes: a seek
  plus one probe per document found, not per document stored.
- The reconcile costs **54** steps per document write (a clear, then one statement that
  re-derives the row *from the truth*), against the **1,661** steps a document write already
  spends — **3.3 %** of a write that happens anyway.

The two arms were compared in four states: covered, one uncovered, uncovered-then-deleted, and
a `unicode61` document the trigram index never held. **They agree in every state** — and the
test proves the comparison can fail by building the disagreement on purpose (drop a document's
grams, skip the reconcile: the truth has one uncovered document, the recorded set has none).

## Decision

**Record the exception set.** A `doc_gram_gap(doc_id INTEGER PRIMARY KEY)` table holds the live
trigram documents the gram index does not hold; `_gram_uncovered()` reads it instead of walking
the corpus. The read stops being a function of the corpus — which is the whole point, since the
corpus only grows.

Three rules come with it, and they are the decision as much as the table is:

1. **Reconcile from the truth, never toggle.** The one statement a document write runs puts the
   document in the set exactly when it is live, trigram-tokenised and holds no gram — and a
   clear runs first. A toggle would need every write path to know which direction it is moving
   in; a reconcile only needs to be called.
2. **The walk stays, as the oracle.** `_gram_uncovered()` keeps a derived implementation behind
   the test suite, and the suite asserts the two agree after every mutation it makes. The
   shipped read is the recorded one; the derived one is what proves it.
3. **A schema change carries a migration that cannot make the owner re-ingest** — the rule
   ADR-0024 set for the tokenizer column. Schema v4 creates the table and reconciles one row
   per live document in the same pass `_backfill_grams()` already makes.

## What this costs, and the failure it prices

The cost is **54 steps on every document write** (3.3 % of the write) and a **new obligation on
every write path**: a path that drops or writes grams and does not reconcile leaves the set
wrong. The failure is asymmetric and that asymmetry is the real risk:

- a row **wrongly present** makes a short query scan one document it did not need — slow, visible
  in a benchmark, never wrong;
- a row **wrongly absent** makes a short query miss a document that has no grams — a **silent
  wrong answer**, which is the class of defect this project treats as worse than any slowness.

That asymmetry is why the derived walk is kept rather than deleted, and why the differential
test is written to fail on the missed call rather than to assert the happy path. If the owner
prefers the conservative reading, the reversal is cheap and stated: drop the table and the read
returns to the walk, with no stored row rewritten — the same reversibility ADR-0028 claimed for
its index.

## Alternatives rejected

- **A per-document `indexed` flag on `documents`.** It is the same information at a worse place:
  a flag on the document row has to be maintained by the same paths, and it cannot be read
  without walking `documents` — which is the cost being removed.
- **A maintained counter (`uncovered_count`).** A number answers "is the index complete", not
  "which documents are missing", and the scan needs the rows. It would still need a second read
  to find them.
- **A cache with a generation stamp.** A short query would still pay a lookup, and the stamp is a
  second thing to keep true; the exception set is smaller and self-describing.
- **Do nothing.** Defensible only if 15.23 steps per live document stayed small. It does not: it
  is linear in the one quantity that only grows.

## Consequences

- Schema **v4**: `doc_gram_gap` created and populated by one reconcile per live document during
  `_migrate()`.
- `_grams_insert`, `_grams_delete`, `_unindex`, `add()`, `delete()` and the backfill each call the
  reconcile — six call sites, and the test suite's differential oracle covers all of them. As
  implemented, three of the six *reach* it rather than each running it: `add()` and `delete()` go
  through `_unindex`, which goes through `_grams_delete`, and `_backfill_grams()` goes through
  `_grams_insert`. One reconcile per document write is the price quoted above, so a second
  unconditional call at every site would have made the ADR's own 3.3 % wrong.
- **The number is taken.** PR #68's posting-list proposal was described as "schema v4" while it was
  only a branch; that shape is **v5** if it ever lands, because this one is a shape change an owner
  has to be migrated for and a version that says otherwise is a lie about cost.
- `_gram_uncovered()`'s contract does not change: same return shape, same "at least N" honesty
  about a truncated answer, so `_short_query()` and `stats()` are untouched.
- `benchmarks/results-gram-coverage.json` becomes the artifact this ADR is read against; the
  claims gate fails the suite if the numbers move and this file does not.

## Addendum — the reporting surface follows the decision (2026-12-24)

The consequence above said `stats()` was untouched. Two increments closed that gap, both on the
reporting surface and neither a schema change:

- **`gram_index.uncovered` reads the recorded set** (`GRAM_GAP_COUNT_SQL`, a `CROSS JOIN` seek of
  `doc_gram_gap` with the same predicate and `blobs` join as the row read). It used to inline its
  own derived `COUNT(*)` over `documents`: 89 / 269 / 989 VM steps at 5 / 17 / 65 live documents,
  against 14 at every size.
- **`gram_index.documents` is now arithmetic, not a scan** (2026-12-24). It was
  `COUNT(DISTINCT doc_id) FROM doc_grams` — a covering scan of every posting row, because
  `doc_grams` is `WITHOUT ROWID` and keyed gram-first. Measured on the same 65-document shape:
  **486 / 1,644 / 6,321** VM steps at 5 / 17 / 65 live documents, against **9** flat for `grams`
  (the same table's `COUNT(*)`) — the largest number left in the report. It is now the live
  trigram documents (`by_tokenizer['trigram']`, a scan of `documents` the report already paid
  for) minus the recorded gap, so the whole `stats()` call at 65 documents falls from **9,088**
  VM steps to **2,767**. `GRAM_COVERED_COUNT_SQL` keeps the retired statement as the suite's
  oracle (`_gram_covered_count_derived()`), the same rule as the uncovered count: the arithmetic
  is compared against the posting table after every write path, a mutation that drops the gap
  subtraction turns four assertions red, and one that puts the scan back turns two red.

No new schema, no new write path, no new invariant: the covered count is derived from the two
recorded numbers beside it, so a missed reconcile shows up in `documents` exactly as it shows up
in `uncovered`.

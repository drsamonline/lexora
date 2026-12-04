# ADR-0029: An add writes the gram index in chunks, not one posting list at a time

- **Status:** Accepted 2026-12-04, under the owner's standing delegation recorded in
  [ADR-0004](ADR-0004-cleaning-error-metric.md) ("decide ADRs yourself", revocable).
  It closes the number [ADR-0028](ADR-0028-gram-digest-delete.md) left open: the delete
  side of schema v4 was made bounded by the document, and the **write** side was still a
  round trip per gram.
- **Date:** 2026-12-04
- **Extends:** [ADR-0027](ADR-0027-schema-v4-gram-postings.md) (the posting-list layout),
  [ADR-0028](ADR-0028-gram-digest-delete.md) (the per-document digest)
- **Evidence:** `benchmarks/gram_write_probe.py` → `benchmarks/results-gram-write.json`;
  `tests/test_gram_write_batch.py` (7 tests, including a byte-identity check against the
  loop this replaces)

## Context

Schema v4 made a gram lookup cost the size of the answer, and ADR-0028 made a delete cost
the size of the document. The write side was never looked at: `_grams_write` merged a
document's id into every posting list it holds **one list at a time** — a `SELECT` for the
list, a decode, an `INSERT` to put it back. On the shape ADR-0028 measured, a
1,200-character Chinese document carries ~1,000 grams, so one `add()` issued ~2,000
statements, of which half were reads that could not change the answer.

The read half is the part that matters, because it is the part that grows with the
**document's vocabulary** and not with the bytes stored.

## What was measured

`benchmarks/gram_write_probe.py`, committed, two catalogs built from the same bodies so
the comparison is between write paths and not between corpora. Same committed Zipfian
Chinese pool as the other two gram probes, trigram tokenizer. Statement counts are the
primary figures — they do not move with the machine, the cache or the load.

Shape `named` (500 documents × 1,200 characters, one 1,018-gram document added on top):

| variant | posting lists read | `doc_grams` statements | add, one run | add, median of 5 |
|---|---|---|---|---|
| `per_gram` (before) | 1,036 | 2,072 | 0.34 s | 0.290 s |
| `batched` (ships) | **3** | **1,039** | 0.39 s | **0.270 s** |

Shape `small` (50 × 300, a 365-gram document): 383 reads → **1**, 766 → 384 statements.

The probe also hashes every posting list, in gram order, in both catalogs and reports
`postings_identical`. It is `true` for both shapes, and the probe exits non-zero when it
is not: a write path that is faster and stores something else is not a fix.

**What this does not buy.** The wall-clock difference is small — 0.290 s → 0.270 s, about
7 %, and the first single run went the other way (0.39 s vs 0.34 s). That is honest and
expected: on a local SQLite file the reads were cheap and the cost is dominated by the
page writes that both paths make. The reason to ship is the 345× fewer reads — the
number that scales with the document's vocabulary and would matter on a cold cache, a
busy page cache or any future remote index — and the 2× fewer statements, which is the
figure that survives a change of machine.

## Decision

`_grams_write` reads its posting lists in chunks of `_GRAM_WRITE_CHUNK` (400) grams with
one `SELECT ... WHERE gram IN (...)`, merges the document's id in memory, and writes each
chunk back with one `executemany`. The merge itself is unchanged: an existing list keeps
its order and gains the id at the end, an id already present is a no-op, and the digest
and coverage marker are still written last in the same transaction.

The chunk size is 400 rather than "as many as fit": the oldest SQLite builds still in the
wild cap bound parameters at 999, and 400 keeps every chunk under that while costing three
chunks for a 1,000-gram document.

## Consequences

- An `add()` costs `ceil(grams / 400)` reads instead of `grams` reads. Nothing about the
  stored bytes, the digest, the coverage marker or the query path changes.
- The pre-ADR-0029 loop is **not** kept in `catalog.py`; it lives in the probe and in the
  test as the reference implementation. A slower path left in the module is a path
  something eventually calls.
- A chunk is one `executemany`, which SQLite runs inside the surrounding transaction, so
  a failure part-way through still leaves the catalog consistent — the same atomicity the
  per-gram loop had, since neither commits mid-document.
- Still open, and now the only unbounded side of the index: `_grams_delete_scan` on a
  catalog with no digest rows (ADR-0028 covers the normal path), and `compact()`'s full
  rebuild.

## Alternatives considered

- **Hash the gram to shorten the key.** Rejected in ADR-0027 and still rejected: it buys
  key bytes and turns an exact answer into a candidate that must be verified.
- **Write posting lists through a temp table and one `UPDATE ... FROM`.** Fewer statements
  still, but it needs SQLite 3.33+ and a second table per add; the gain over chunking is
  small and the format risk is not.
- **Batch only when the document is large** (a threshold). Rejected: two paths to test,
  and the chunked path is never slower in the measurement.

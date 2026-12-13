# ADR-0028: `doc_grams` gains one index, because the delete's walk was the corpus

- **Status:** Accepted 2026-12-12 by the Forge cycle, under the same standing delegation
  [ADR-0025](ADR-0025-gram-index-layout.md) was accepted under ("decide ADRs yourself",
  revocable). It **adds an index and changes no stored row**, so if the owner disagrees, dropping
  `doc_grams_by_doc` returns the archive to its previous behaviour with no data to rewrite.
- **Date:** 2026-12-12
- **Extends:** [ADR-0024](ADR-0024-tokenizer-recording.md) (the short-query path),
  [ADR-0025](ADR-0025-gram-index-layout.md) (the gram table's layout — unchanged here)
- **Evidence:** `benchmarks/compact_rebuild_probe.py` → `benchmarks/results-compact-rebuild.json`
  (`grams_walk`); `benchmarks/gram_index_probe.py` → `benchmarks/results-gram-index.json`
  (`index_cost`); `tests/test_grams_delete_scan.py`, `tests/test_gram_index_probe.py`
- **Numbering:** ADR-0027 is reserved by the schema-v4 posting-list proposal in PR #68, so this
  decision takes the next free number rather than colliding with a PR that is still open.

## Context

`doc_grams` is keyed **gram-first**: `PRIMARY KEY (gram, doc_id)`, `WITHOUT ROWID`. That key is
right for every query — each one asks "which documents hold this gram" — and it is the wrong key
for the one write that filters on the *second* column:

```sql
DELETE FROM doc_grams WHERE doc_id = ?      -- _grams_delete, called by _unindex
```

A primary key whose leading column is `gram` cannot answer a predicate on `doc_id`. So the delete
planned as `SCAN doc_grams`, and its cost was the size of the **corpus**, not of the document
being deleted. `_unindex` calls it on every superseded version and every tombstone, so `add()`
paying it on each edit is the common path, not an edge case.

PR #73 named the call (`_grams_delete_scan`) as the other unbounded one beside `compact()`. The
row's instruction was to **measure it before changing it**, which is what happened.

## What was measured

`measure_grams_walk()` in the compact-rebuild probe builds the same 60-gram target document
beside two corpora — 2 and 16 fillers, every document trigram-tokenised — and records, for the
shipped statement (`GRAMS_DELETE_SQL`, imported rather than copied):

| corpus | `grams_in_table` | `target_grams` | plan | `vm_steps` |
|---|---|---|---|---|
| 2 fillers | 192 | 60 | `SCAN doc_grams` | 7 |
| 16 fillers | 1,127 | 60 | `SCAN doc_grams` | 35 |

`vm_steps` is SQLite's own work for the statement, counted by a progress handler and rolled back
in a savepoint, so the figure is deterministic for one statement over one database and does not
depend on how busy the machine is. A 5.9× corpus cost 5× the work, for a document whose own gram
count never moved: **the walk was bounded by the table.**

With `doc_grams_by_doc`, the same statement plans as
`SEARCH doc_grams USING COVERING INDEX doc_grams_by_doc (doc_id=?)` and measures **4 VM steps at
both corpus sizes**.

## Decision

1. `doc_grams_by_doc` — `CREATE INDEX IF NOT EXISTS doc_grams_by_doc ON doc_grams(doc_id)` — is
   created at `_create_schema()` and again, unconditionally, in `_migrate()`, so an archive made
   before this ADR gains it on its next open. A migration that made a user re-ingest would not be
   a migration, and an index needs no re-ingest at all.
2. **The schema version stays 3.** The rows did not change shape; an index is not a version. A
   "v4" that means "an index you do not have to act on" would misstate the cost of upgrading,
   and `SCHEMA_VERSION` is already spoken for by the posting-list proposal in PR #68.
3. `_grams_delete` runs a named constant (`GRAMS_DELETE_SQL`) so that a test can plan the
   statement the code actually ships instead of a copy of it.
4. Nothing else about the gram table changes: the layout ADR-0025 measured, the gram-first key
   for queries, and the backfill are all untouched.

## Consequences

- **A delete is bounded by the document.** The cost of `add()` on an existing path, of `delete()`
  and of a superseded version all stop growing with the archive.
- **The index costs space, and it is now measured rather than asserted** (`measure_index_cost()`
  in `benchmarks/gram_index_probe.py` → the `index_cost` block of
  `benchmarks/results-gram-index.json`, 2026-12-13):

  | shape (ADR-0025's) | `doc_grams` | `doc_grams_by_doc` | index as % of table |
  |---|---|---|---|
  | 1 doc × 20,000 chars | 81,920 B | 73,728 B | **90.00 %** |
  | 50 docs × 4,000 chars | 1,548,288 B | 1,363,968 B | **88.10 %** |
  | 500 docs × 400 chars | 3,067,904 B | 2,695,168 B | **87.85 %** |

  **That is close to a second copy of the table, not a small entry per row**, and the reason is the
  key: `doc_grams` is `WITHOUT ROWID`, so a secondary index cannot point at a rowid — it carries the
  primary key columns (`gram`, `doc_id`) itself, which is the same text again in a different order.
  The bytes per row agree: ~14 B in the table, ~13 B in the index.

  It was still accepted, because the table is written on every edit and read on every 1–2 character
  query, and the write was the unbounded half — a delete that walked the corpus is the defect that
  stops `add()` scaling. But the trade is now stated: **bounded deletes cost ~88 % more disk on the
  gram table.** If that price is ever refused, the alternative is a schema change (a rowid table,
  whose secondary index would store 8 bytes a row instead of the gram), not dropping the index and
  returning the delete to a scan. ADR-0025's own layouts already cost 3.32×–13.72× the payload, so
  the honest reading is that the gram table is the expensive part of this design and the index is
  not where it got expensive.
- **PR #68 rebases onto it.** A schema-v4 posting list per gram replaces this table's layout, and
  whatever replaces it must keep the property this ADR buys: a delete's work is proportional to
  the document, not to the corpus. The test that would notice is
  `test_the_walk_stays_proportional_to_the_document`.
- **Five mutations were run and each went red on its own test:** no index (7 tests),
  `... WHERE doc_id = ? OR 1` (7), a no-op `_grams_delete` (1), the index created only on create
  (1), and the measurement reporting the table's row count where the document's belongs (4).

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

## What a short query costs, and it was the plan and not the key (measured 2026-12-17)

ADR-0028 bounded the **write**. The read that shares the table — `_gram_rowids`, the statement
behind every one- and two-character query — was never measured, and the worklist row that raised it
stated the cause as a scan: "`EXPLAIN QUERY PLAN` for `SELECT doc_id FROM doc_grams WHERE gram=?` is
a scan of the whole `WITHOUT ROWID` table today". Measured, that is wrong, and the real defect is
one layer further in:

| statement | plan | verdict |
|---|---|---|
| `SELECT doc_id FROM doc_grams WHERE gram = ?` | `SEARCH doc_grams USING PRIMARY KEY (gram=?)` | a key lookup; never a scan |
| what shipped (`JOIN documents …`) | `SEARCH d USING COVERING INDEX documents_live (deleted=? AND superseded=?)` → `SEARCH g USING COVERING INDEX doc_grams_by_doc (doc_id=? AND gram=?)` | **walks every live document**, probing the gram table once per document |

The primary key was doing its job. The join was not: SQLite drove from `documents_live`, so the
cost of answering "which documents hold this gram" grew with the number of live documents, for a
posting list one row long. Measured on the real `Catalog` at three corpus sizes, with a gram exactly
one document holds (`measure_lookup_walk()` in `benchmarks/gram_index_probe.py` → the `lookup` block
of `benchmarks/results-gram-index.json`; `vm_steps` is SQLite's own instruction count, counted by a
progress handler at granularity 1, so it is a figure and not a stopwatch reading):

| live documents | `doc_grams` rows | posting rows | shipped (`JOIN`) | now (`CROSS JOIN`) |
|---|---|---|---|---|
| 3 | 202 | 1 | **33** steps, drives from `documents` | **19** steps, drives from `doc_grams` |
| 17 | 1,165 | 1 | **131** steps | **19** steps |
| 65 | 4,521 | 1 | **467** steps | **19** steps |

A ×21.67 corpus cost the old statement ×14.15 the work, for an answer that never changed size; the
shipped statement costs ×1.00. So the fix is a **planner hint and not an index**: `GRAMS_LOOKUP_SQL`
joins with `CROSS JOIN`, which forbids SQLite from reordering the loop, so `doc_grams` is searched
by its primary key and each posting row is checked against `documents`. The rows returned are
identical — `test_the_shipped_statement_is_the_one_that_is_planned` holds the plan and the answer,
`test_the_method_runs_the_named_statement_and_not_a_copy` holds `_gram_rowids` to the constant, and
`test_the_short_query_is_bounded_by_the_gram_and_not_by_the_corpus` holds the ratio. Dropping the
hint turns the first red; giving `_gram_rowids` its own copy of the SQL turns the second red; and the
measurement's own before/after arms move from ×1.00 to ×14.15 if the constant is planned as the old
join.

No new index was added, and the answer to the question this row asked — "does the same index serve
both paths, or does the lookup need its own?" — is that neither is needed: `doc_grams_by_doc` serves
the delete, the primary key serves the lookup, and the read path's problem was the loop order rather
than a missing structure.

## What the other half of a short query costs: a set difference, walked twice (measured 2026-12-18)

The lookup above is now bounded by the gram. The statement beside it in `_short_query` is not, and
had never been measured: `_gram_uncovered()` asks **which live trigram documents hold no gram** —
the set difference between `documents` and `doc_grams(doc_id)` — and it ran on every short query.

It ran **twice**. `SELECT COUNT(*)` for a total, then a `LIMIT`ed read of the same rows; the total
was only ever compared against the limit (`total_missing > len(missing)`), so the second walk bought
nothing. Measured the same way as the lookup — the real `Catalog`, three corpus sizes, `vm_steps`
from a progress handler at granularity 1 (`measure_uncovered_walk()` in
`benchmarks/gram_index_probe.py` → the `uncovered` block of `benchmarks/results-gram-index.json`):

| live documents | `doc_grams` rows | before (`COUNT` + rows) | now (one `LIMIT + 1` read) |
|---|---|---|---|
| 3 | 134 | **119** steps (59 + 60) | **60** steps |
| 17 | 1,097 | **539** steps (269 + 270) | **270** steps |
| 65 | 4,453 | **1,979** steps (989 + 990) | **990** steps |

The two findings point in opposite directions, which is why the row asked for a measurement before
a decision:

- **The walk is the corpus, and no index changes that.** A ×21.67 corpus costs ×16.50 the work,
  **15.23 VM steps per live document** on every short query. The plan is
  `SEARCH d USING INDEX documents_live (deleted=? AND superseded=?)` → `CORRELATED SCALAR SUBQUERY 1`
  → `SEARCH g USING COVERING INDEX doc_grams_by_doc (doc_id=?)`: `doc_grams_by_doc` answers "does
  *this* document have grams" and is already used, but a **difference** has no index to seek — every
  live document must be visited to prove it is covered. This is not the lookup's defect in another
  place; it is the shape of the question.
- **The count was pure duplication.** Removing it halves the work at every size (×1.98 at 65 live
  documents) and leaves the slope untouched (×16.63 → ×16.50), which is what a second walk of the
  same rows looks like: same growth, twice the constant.

So the change is one statement and no schema: `GRAMS_UNCOVERED_ROWS_SQL` fetches
`SHORT_QUERY_SCAN_LIMIT + 1` rows, the extra row is what proves the limit bit, and
`GRAMS_UNCOVERED_COUNT_SQL` is retired — kept in the module only so the probe can plan the statement
that was retired, exactly as it plans `GRAMS_LOOKUP_SQL`. `_gram_uncovered` now returns the rows and
"how many there are at least" (exact up to the limit, `limit + 1` beyond it), which is all the caller
ever asked. `LIVE_TRIGRAM_WHERE` became one module constant so the backfill, the scan and this walk
cannot disagree about which documents are in scope.

**What this does not fix, stated as the number it is:** a short query still pays ~15 VM steps per
live document to prove the index is complete. At 65 documents that is 990 steps — invisible; at
100,000 it is ~1.5 M, which is not. Making it go away needs coverage to be *recorded* rather than
re-derived (a per-document "indexed" flag, or a counter maintained by `_grams_insert` /
`_grams_delete`), and that is a schema change with its own failure modes — a counter that drifts is
a silent wrong answer, which is worse than a walk. It is recorded here as the open question rather
than guessed at, and it is the next increment on the worklist row.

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

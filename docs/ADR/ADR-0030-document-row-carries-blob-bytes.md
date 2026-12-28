# ADR-0030: the document row CARRIES its blob's two byte numbers (schema v5)

- **Status:** Accepted 2026-12-28 by the Forge cycle, under the same standing delegation
  ADR-0025 / ADR-0028 / ADR-0029 were accepted under ("decide ADRs yourself", revocable).
  Landed in the same cycle: `SCHEMA_VERSION` is 5, the migration backfills an older
  catalog on open, and `tests/test_stats_report.py` holds the measurement and the oracle.
- **Date:** 2026-12-28
- **Extends:** [ADR-0029](ADR-0029-gram-coverage-recorded-or-derived.md) (the same
  recorded-vs-derived trade, one table further in)
- **Evidence:** `tests/test_stats_report.py` (`test_the_report_is_cheaper_than_the_join_it_replaced`,
  `test_the_carried_bytes_answer_what_the_join_answered_after_every_write_path`,
  `test_a_v4_catalog_gets_its_document_bytes_backfilled_on_open`)

## Context

The one grouped pass over `documents` in `stats()` answered the two live byte sums with a
`LEFT JOIN blobs` — one index lookup per document row. Measured at 65 documents (VM steps
with a progress handler at granularity 1):

| statement | VM steps |
|---|---|
| the pass as shipped, with the `LEFT JOIN` | 1,862 |
| the same grouped pass, join removed, **no byte sums at all** | 1,074 |
| the same grouped pass, sums taken from columns on `documents` | 1,470 |
| the whole `stats()` call, before → after | 1,925 → 1,533 |

So the join was **788 of the 1,862** — the last per-row lookup left in the report.

## Decision

`documents` carries `canonical_bytes` and `stored_bytes`, copied from the blob at insert.
The blob is immutable per SHA-256 and a document row's blob never changes after insert, so
the copy cannot drift; a superseded version keeps the OLD blob's numbers because it is a
different row. The cost on the write is **4 VM steps per `add()`** (1,239 → 1,243) and no
extra pages on insert. The row shape changed, so `SCHEMA_VERSION` is **5**; a v4 catalog
is backfilled on open from the blob each document names (a migration that made the owner
re-ingest would not be a migration). A missing blob row backfills to 0 — the same answer
the `LEFT JOIN` gave a missing blob.

The joined statement is kept in `tests/test_stats_report.py` as the **oracle** the carried
numbers are compared with after every write path, the way `STATS_BLOBS_SQL` is held to
the recorded blob totals.

## What was not taken

Leaving the join: 788 VM steps at 65 documents, growing with the table, against 4 steps
per write — the copy is the cheaper read by 392 steps on the pass alone.

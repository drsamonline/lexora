# Changelog

## Unreleased

**Measured: which index the `documents` INSERT pays for — the `UNIQUE(path, version)` auto-index is 14 of its 76 VM steps, and none of the three can go (2027-01-02).** The 2027-01-01 measurement left the `documents` INSERT (76 of one `add()`'s 1,355 attributed steps, 5.6 %) as the largest statement after the gram insert, and asked which of the three indexes it maintains — the `UNIQUE(path, version)` auto-index, `documents_path`, `documents_live` — costs the most. Measured in one `add()` at 65 documents, taking each index away in turn: the UNIQUE auto-index (the table rebuilt without the constraint, because SQLite refuses to `DROP INDEX` it — "index associated with UNIQUE or PRIMARY KEY constraint cannot be dropped") is **14 of the 76 steps, 18.4 %**, more than the other two together; `documents_live` is **4** (76 -> 72) and `documents_path` **3** (76 -> 73); both named indexes together are 9 (76 -> 67). And the answer to "so which one can go" is **none**: taking any one away makes the WHOLE `add()` more expensive, not cheaper — 1,355 becomes 1,364 (no UNIQUE), 1,370 (both named), 1,375 (`documents_live`), 1,376 (`documents_path`), because the same indexes are read by the `MAX(version)` lookup, the supersede SELECT and the `doc_gram_gap` reconcile walk that run beside the insert. `tests/test_add_cost.py` 5 -> **7 tests**: the four index removals measured and pinned (each costs the insert something; the UNIQUE auto-index is the largest, in an 8–20 band; both named together are no cheaper than the larger alone) and every removal shown to raise the whole `add()`; plus the fixture's premise run — SQLite refuses the auto-index drop, the rebuilt table carries exactly the two named indexes, keeps all 64 rows, and no longer refuses a duplicate (path, version). Both new tests go red with `documents_live` removed from the schema. **No code changed.** Suite **968 -> 970 passed**, 15 skipped; ruff 85 findings before and after, none new; linkcheck clean. The README's CI count moves with it (**1009 -> 1011 passed**).

**Measured: the `doc_gram_gap` reconcile is TWO statements and 2.9 % of one `add()` — and no
single statement does the same work (2027-01-01).** The 2026-12-31 measurement left the
reconcile as the named next target: ADR-0029 makes one document write run
`GRAM_GAP_CLEAR_SQL` (`DELETE FROM doc_gram_gap WHERE doc_id = ?`) and then
`GRAM_GAP_RECONCILE_SQL` (an `INSERT OR IGNORE ... SELECT` that re-derives the row from the
truth), and the question was whether one statement could do both halves. Measured in one
`add()` at 65 documents with the same progress handler at granularity 1: **8 VM steps for
the clear and 31 for the reconcile — 39 of the 1,335 attributed, 2.9 %**, one execution of
each. It cannot be one statement: the halves move the row in opposite directions (a document
that has just gained grams must LEAVE the set, one that has just lost them must ENTER it),
SQLite has no `MERGE` and no data-modifying CTE. `tests/test_add_cost.py` 3 → **5 tests**:
the reconcile's two statements are pinned (exactly one clear and one reconcile per `add()`,
sum in a 25–60 band, under 5 % of the attributed steps) and the two single-statement
candidates are RUN against the derived oracle — the reconcile alone leaves a stale gap row
(recorded 1, truth 0) and the clear alone leaves a document uncovered (recorded 0, truth
1), so neither is a substitute. Both mutations (the clear dropped; a second reconcile per
write) turn the first test red. **No code changed.** Suite **966 → 968 passed**, 15 skipped
in this sandbox; ruff clean on the file, 85 findings in the tree before and after, none
new. The README's CI count moves with it (**1007 → 1009 passed**).

**Changed: the gram loop is ONE batched `INSERT` per chunk, not one statement per gram —
one `add()` at 65 documents falls 1,496 → 1,355 VM steps (2026-12-31).** The 2026-12-30
measurement named the per-gram `doc_grams` insert as 76.5% of one `add()` — 1,127 steps in
49 `executemany` executions. `_grams_insert` now hands the document's grams over in
multi-row `INSERT OR IGNORE INTO doc_grams(gram, doc_id) VALUES (?, ?), (?, ?), …`
statements of `GRAM_INSERT_CHUNK` (100) pairs, sorted by gram, so the `WITHOUT ROWID`
primary key and `doc_grams_by_doc` are filled in key order and the fixed per-statement
cost is paid once. Measured with the same progress handler at granularity 1: the gram
statement is **1 execution and 989 steps (74.1% of the 1,335 attributed)** and the whole
`add()` is **1,355 steps, down 141 (9.4%)**. What is left is per row — ~20 VM steps for
each gram's two b-tree inserts — which is the part batching cannot reach. A document
longer than a chunk is split, not truncated. `tests/test_add_cost.py` 2 → **3 tests**: the
total re-pinned (1,250–1,450), the share (> 70%) and the largest-statement check kept, the
loop asserted to run **one** statement for a 49-gram document, and a new chunk-boundary
test (a 150-character document: `ceil(grams / 100)` statements, every gram in the table
afterwards). The mutation — putting the `executemany` back — turns the total and the
count red. Suite **959 → 960 passed**, 15 skipped in this sandbox; ruff **56** findings,
none new. The README's CI count moves with it (**1006 → 1007 passed**).

**Measured: one `add()` at 65 documents costs 1,496 VM steps, and 76.5% of it is the
per-gram `doc_grams` insert (2026-12-30).** The read path was the last increment; this is
the WRITE path question row 7's note named — what does `add()` of a new document cost at
65 documents, and which single statement is the largest part of it — asked with SQLite's
own progress handler (granularity 1) and attributed per statement through the trace
callback. One `add()` of a new trigram document at 65 documents costs **1,496 VM steps**;
**1,473** of them fall inside a traced statement. **1,127 — 76.5% — are the 49 executions
of `INSERT OR IGNORE INTO doc_grams(gram, doc_id) VALUES (?, ?)`, one per distinct gram**
(`_grams_insert`, an `executemany` over `path | title | body`), ~23 VM steps each. The
next largest is the `documents` INSERT at **76** (5.2%), then the two `meta` counter
updates at **24** each (1.6%), the FTS block writes at **42** for three rows, the
`doc_gram_gap` reconcile at **31**, the `blobs` INSERT at **29**, the two `PRAGMA
data_version` reads at **28**, and the `MAX(version)` lookup at **15**. Nothing is
changed: the loop is the named target and changing it is its own increment. New
`tests/test_add_cost.py` (2 tests) pins the total (1,400–1,600), the share (> 70%), that
the gram insert IS the largest by more than 3× the runner-up, that the loop runs exactly
one statement per distinct gram (the count read from `_grams()` itself) at 10–40 VM steps
each, and that the attribution covers ≥ 95% of the whole call. Both go red when the
`executemany` is removed (measured). Suite **957 → 959 passed**, 16 skipped in this
sandbox; ruff clean on the new file; the README's CI count moves with it (**1004 → 1006
passed**).

**Measured and NOT taken: a recorded per-(tokenizer, deleted, superseded) document aggregate
(2026-12-29).** The one grouped pass over `documents` is the last walk left in `stats()` —
**1,470 of the report's 1,533 VM steps at 65 documents**. The question the WORKLIST row left
open was whether a recorded aggregate (one row per `(tokenizer, deleted, superseded)` group
with its count and its two byte sums, moved on every write the way the blob totals in `meta`
are) is cheaper than that pass. **On the read side it is:** the table reads in **14 VM steps**
(38 with four groups) against the pass's 1,470. **The write side is what decides it:** the
upsert an `add()` would do costs **47 VM steps**, the move a supersede or a delete would do
**37** (so **84** for either), and the first open of an older catalog pays a **1,497-step**
backfill. That is **~31 writes per `stats()` call** before it breaks even — and `stats()` is a
report the CLI runs once per verb (`lexora db init`, `lexora db stats`; nothing in the GUI
calls it), so it does not pay. No `doc_aggregates` table is added, no write path changes, no
schema change; the pass stays. `tests/test_stats_report.py` 15 → **16 tests**: the measurement
above is pinned — the schema must carry no `doc_aggregates` table, the aggregate read is
measured cheaper than the pass (so the question is not settled by the read alone), the two
write statements are measured warm, and the break-even must still be above 20 writes per
`stats()` call. One mutation red on its own case: a `doc_aggregates` table added to
`_create_schema()` turns the test red. Suite **955 → 956 passed**, the same 7 environment
failures and 15 skipped in this sandbox; ruff **56** findings, none new. The README's CI
count moves with it (**1003 → 1004 passed**), because the gate-kit `claims` job checks every
"N passed" the README states against the number the suite just printed.

**Changed: the document row CARRIES its blob's two byte numbers, so `stats()` no longer LEFT JOINs `blobs` per row (schema v5, 2026-12-28).** The one grouped pass over `documents` joined `blobs` once per document row for `canonical_bytes` and `stored_bytes` — **measured at 65 documents: the pass was 1,862 VM steps and the same pass without the join and without any byte sums was 1,074, so the join was 788 of it** (a per-row index lookup). `documents` now carries `canonical_bytes` and `stored_bytes`, copied from the blob at insert: the pass is **1,470 VM steps** and the whole `stats()` call **1,925 → 1,533**; `add()` costs **4 more VM steps** (1,239 → 1,243) and takes no extra pages on insert. The blob is immutable per SHA-256 and the document row's bytes are fixed at insert, so the copy cannot drift; a v4 catalog is **backfilled on open** from the blob each document names (`_backfill_document_bytes()`), no re-ingest. The three `SELECT d.*, b.canonical_bytes, …` reads (`get()`, `list()`) take the bytes from the document row now instead of selecting them twice. `SCHEMA_VERSION` **4 → 5**. `tests/test_stats_report.py` 11 → **15 tests**: the carried pass is compared with the retired joined statement after every write path (empty, deduplicated add, supersede, tombstone, `compact()`, reopen); the measurement above (the shipped pass is cheaper than the joined pass, and the whole report is cheaper than that one joined statement was); a v4 catalog stripped of the columns is backfilled on open and agrees with the oracle; and the mutation — one row whose carried bytes are zero, the way a missed copy would leave it — turns the differential assertion red. Suite **951 → 955 passed**, the same 7 environment failures (doctor 5, offline 2) and 15 skipped in this sandbox; ruff 56 findings, none new.

**Changed: the blob totals are RECORDED in `meta`, not walked on every `stats()`.** `stats()`
answered `blobs` with `SELECT COUNT(*), SUM(stored_bytes) FROM blobs` — the last walk left in the
report, **273 VM steps at 65 blobs** (~4.2 a row, growing with the table) and dead documents
included, because a blob whose every document is dead stays until `compact()` removes it. Two
counters beside `schema_version` (`blob_count`, `blob_stored_bytes`) now hold those totals and
move in the same transaction as the row they describe: `add()` bumps them only when its
`INSERT OR IGNORE INTO blobs` actually inserted a row (a deduplicated add is a no-op, so one blob
is still one blob in the total), and `compact()` decrements by the `stored_bytes` of each orphan
it deletes. An existing catalog is **backfilled on open** from the walk itself — no re-ingest, no
schema version bump (no row changed shape). Reading the two counters costs **40 VM steps** at 65
blobs against the walk's **273**; the whole `stats()` call at 65 documents is **1,925** steps.
`STATS_BLOBS_SQL` is kept as the suite's **oracle**, the way ADR-0029 holds the recorded gram gap
to the corpus. `tests/test_stats_report.py` 6 → **11 tests**: the counters are compared with the
walk after every write path (empty, live, a deduplicated add, a supersede, a tombstone,
`compact()`, a reopen); an older catalog whose two `meta` keys are deleted is backfilled on open
and stays in step afterwards; the report is traced and asserted to run no statement that SCANS
`blobs` (and not `STATS_BLOBS_SQL` itself), with the recorded read measured cheaper than the
walk; and two mutations — an `add()` that inserts the blob without moving the counter, and a
`compact()` that deletes the orphan without moving it — each turn the differential assertion red
on their own case. Suite **947 → 952** total, **908 → 913 passed**, the same 39 environment
failures and 16 skipped in this sandbox; ruff **85 → 85** findings, none new.

**Measured and NOT taken: a covering index on `blobs(stored_bytes)`.** The `blobs` aggregate in
`stats()` (`COUNT(*)` and `SUM(stored_bytes)` over the whole table, dead documents included — a
blob whose every document is dead stays until `compact()` removes it, so it cannot be folded into
the one pass over `documents`) is the last walk left in the report: **273 VM steps at 65 blobs**,
~4.2 a row, growing with the table. The question the WORKLIST row left open was whether a
covering index makes that an index-only scan cheaper than the table walk, and what it costs the
write. **It does not.** The plan does become `SCAN blobs USING COVERING INDEX blobs_stored`, and
the VM steps are the SAME — **273 with and 273 without** — because an index scan still visits
every row; while every `INSERT INTO blobs` costs **5 more VM steps (32 → 37)** and the index
takes a page of its own (**4,096 B at 65 blobs** against the table's 24,576 B). No index is
added. `STATS_BLOBS_SQL` is now the named statement `stats()` runs, and `tests/test_stats_report.py`
gains 2 tests: the aggregate counts a blob whose only document is dead (the reason it is a walk
of its own) and goes to 0 after `compact()`; and the measurement above, which asserts the shipped
plan is a plain `SCAN blobs` with no covering index, then that adding `blobs_stored` leaves the
steps no lower and raises the insert's — so putting the index in the schema turns the suite red.
Two mutations each red on their own case (the index added to the schema → the plan test;
the aggregate counting live blobs only → the dead-blob test and two others). Suite **945 → 947
passed**, 16 skipped in this sandbox, ruff **85 → 85** findings, none new. No schema change, no
new write path.

**Changed: `stats()` reads `documents` once, not three times.** The report walked the same table
three times to answer one question — the deleted/superseded flag counts (**663** VM steps at 65
documents), the live sums over `blobs` (**864**) and the tokenizer histogram (**944**): **2,471**
steps to read one table once, and the whole report cost **2,767**. One grouped pass
(`STATS_DOCUMENT_PASS_SQL`: `GROUP BY d.tokenizer, d.deleted, d.superseded` with one `LEFT JOIN`
to `blobs`) answers all three — the group size is the count, the flags are in the key, the byte
sums come from the same row — so the pass costs **1,862** at 65 documents and the whole `stats()`
call **2,158** (pass at 5 / 17 / 65 documents: 182 / 518 / 1,862; whole report: 238 / 622 /
2,158). `by_tokenizer` is built from the live groups only, so a tokenizer that holds nothing live
still does not appear in it. `tests/test_stats_report.py` (4 tests) keeps the three retired
statements as the oracle and compares the report to them in every state a catalog can be in —
empty, live, a unicode61 document, superseded, deleted, a version that is BOTH (a later
`delete()` tombstones superseded versions too), a tokenizer with nothing live; counts what
SQLite was actually asked through a trace callback and `EXPLAIN QUERY PLAN` (exactly one
statement in the report SCANS `documents`, and it is the shipped pass); and measures the cost at
65 documents — one pass cheaper than the three walks, and the whole report cheaper than the three
walks (**2,767 > 2,471**, so the three-walk code cannot pass it). Three mutations each red on
their own case: the old three-walk body (three scans, cost test red), `GROUP BY` without
`superseded` (differential red), the histogram built from every group (differential red). Suite
**947 → 951 passed**, 15 skipped in this sandbox, ruff **85 → 85** findings, none new. No schema
change, no new write path.

**Changed: `gram_index.documents` is arithmetic now, not a scan of every posting row.** It was
`COUNT(DISTINCT doc_id) FROM doc_grams` — a covering scan of every posting row, because `doc_grams`
is `WITHOUT ROWID` and keyed gram-first, so "which documents hold a gram" is a walk of the whole
table. **Measured on the 65-document shape ADR-0029 quotes:** 486 / 1,644 / **6,321** VM steps at
5 / 17 / 65 live documents, against **9** steps flat for `grams` (the same table's `COUNT(*)`) —
the largest number left in the report. It is now the live trigram documents (`by_tokenizer
['trigram']`, a scan of `documents` the report already paid for) **minus** the recorded gap
(`GRAM_GAP_COUNT_SQL`, a seek of an empty set), so the whole `stats()` call at 65 documents falls
from **9,088** VM steps to **2,767**. `GRAM_COVERED_COUNT_SQL` keeps the retired statement as the
suite's oracle (`_gram_covered_count_derived()`), the same rule ADR-0029 set for the uncovered
count: the arithmetic is compared against the posting table after every write path the catalog has,
and a structural guard holds the derived statement to one executable occurrence, so putting the
scan back in `stats()` turns the suite red. `tests/test_gram_gap.py` 11 → **14 tests**: the
differential assertion now compares `gram_index.documents` after every write path, a mutation drops
the gap subtraction and shows the count going stale with the set, and the cost test asserts the
whole report costs less at 65 documents than the statement it used to run on its own. Three
mutations each red on their own assertions. Suite **938 → 941 passed**, 16 skipped, ruff **85 → 85**
findings, none new. No schema change, no new write path.
**Changed: `stats()` stopped walking the corpus — the reporting surface reads the recorded set too
(ADR-0029's last read path).** ADR-0029 replaced the uncovered probe on the *query* path and left
`stats()` alone, so `gram_index.uncovered` was still answered by its own derived `COUNT(*)` over
`documents` — the same set difference, on the one surface an owner actually looks at. It now runs
`GRAM_GAP_COUNT_SQL`, a `CROSS JOIN` seek of `doc_gram_gap` with the same predicate and the same
`blobs` join as the row read, so the two cannot disagree about which documents count. **Measured, on
the 65-document shape ADR-0029 quotes:** the derived count costs **89 / 269 / 989** VM steps at
5 / 17 / 65 live documents (~15.2 per document, growing), the recorded count costs **14 at every
size** — and the whole `stats()` call goes from **9,088** steps at 65 documents to 793 + 14, i.e. the
uncovered total falls from ~11 % of the report to ~0.2 %. `_gram_uncovered_count_derived()` keeps the
retired statement as the suite's oracle. Four tests in `tests/test_gram_gap.py` hold it: the
differential assertion now compares `stats()` against the walk after **every** write path, a
mutation removes the reconcile call and shows `stats()` going stale with the set, the planner is
asserted to drive from `doc_gram_gap` (`SCAN g` → `SEARCH d USING INTEGER PRIMARY KEY`), and a stale
row for a prose document is shown not to be counted. Three mutations each red on their own test.
Suite **934 → 938 passed**, 16 skipped, ruff **85 → 85** findings, none new.

**Changed: a short query stopped paying for the corpus. The gram index now RECORDS the documents it
does not hold (schema v4, ADR-0029).** `_gram_uncovered()` used to answer "which live trigram
documents hold no gram" with a set difference between `documents` and `doc_grams(doc_id)` — a
question no index answers, so every 1–2 character query walked every live document: measured 60 /
270 / **990** VM steps at 3 / 17 / 65 live documents, **15.23 steps per live document**, growing
with the one quantity that only grows. It now seeks `doc_gram_gap`, an exception set that is *empty*
in an ordinary catalog: **16 steps at every size**, and 46 when one document is genuinely uncovered
(against 70 / 280 / 1,000 for the walk). The price is paid on the write instead — **54 steps per
document write**, against the **1,661** a write already spends, i.e. **3.3 %**. The set is
reconciled *from the truth* on every path that writes grams or flags (`_grams_insert`,
`_grams_delete` via `_unindex`/`add()`/`delete()`, and the backfill), never toggled: a toggle needs
every path to know which direction it is moving in, a reconcile only needs to be called. The derived
walk stays as `_gram_uncovered_derived()`, the suite's oracle, because the failure is asymmetric — a
row wrongly present costs a scan, a row wrongly **absent** makes a search miss a document and say
nothing. **Schema v4 migrates in place:** `_migrate()` creates the table and reconciles one row per
live document on open, and a v3 catalog keeps every document and every blob (no re-ingest, ADR-0024's
rule). Seven tests in `tests/test_gram_gap.py` compare the two arms after every write path, prove the
comparison can go red by removing the reconcile call, and assert the read is a seek of the set rather
than a scan of `documents`; the probe now aliases the shipped SQL instead of copying it, and still
reproduces 60 / 270 / 990 and 16 / 46 / 54. Suite **893 → 900 passed** in this sandbox with the
same 34 environment failures on both sides (the 7 `test_doctor_cli`/`test_offline`/GUI ones CI quotes
are the same class); ruff **81 → 81** findings, none new.

**Fixed: the walk that proves the gram index is complete ran twice on every short query, and it had
never been measured.** `_gram_uncovered()` asks which live trigram documents hold no gram — the set
difference between `documents` and `doc_grams(doc_id)` — and it did it with `SELECT COUNT(*)` for a
total, then a `LIMIT`ed read of the same rows. The total was only ever compared against the limit, so
the second walk bought nothing. Measured on the real `Catalog` at 3 / 17 / 65 live documents: **119 →
539 → 1,979 VM steps** as it shipped, **60 → 270 → 990** as one `LIMIT + 1` read, i.e. the count was
×1.98 of the work at 65 live documents. The slope did not move (×16.63 → ×16.50 over a ×21.67
corpus), and that is the finding rather than a disappointment: a difference between two tables has
no index to seek, so the walk is the corpus either way — **15.23 VM steps per live document on every
short query**. That number is now in ADR-0028, with what it would take to remove it (record coverage
instead of re-deriving it, a schema change with its own silent-wrong-answer failure mode) and why it
was not done in the same commit. `measure_uncovered_walk()` in `benchmarks/gram_index_probe.py`
carries both arms plus a one-uncovered-document case in `benchmarks/results-gram-index.json`;
`LIVE_TRIGRAM_WHERE` became one module constant so the backfill, the scan and the walk cannot
disagree about scope. Six tests, five mutations each red on its own assertion (the `LIMIT` fetch, the
count put back, the artifact's after arm, the before arm that forgets to add the count, an ADR figure
the artifact does not produce). The first drift guard asserted the artifact's exact `vm_steps` and
went red in CI on this commit — 70 steps where this sandbox measured 59, same statement, same data —
because `vm_steps` is SQLite's instruction count and belongs to the SQLite BUILD; it now compares the
plan, the rows and the before/after ratio (as a band, 1.2–3.0: CI's SQLite measured ×2.55 at the
smallest corpus where this sandbox measures ×1.98), which is what the finding actually is. Suite **907 → 913 passed**, the same 7 environment failures; ruff
holds at 81 pre-existing.

**Fixed: a one- or two-character query walked every live document, and the index was not the
problem.** The worklist row said the cause was `SELECT doc_id FROM doc_grams WHERE gram = ?` scanning
a `WITHOUT ROWID` table. Measured first, it does not: that statement plans as
`SEARCH doc_grams USING PRIMARY KEY (gram=?)`. The statement that actually ships, `_gram_rowids`'
join against `documents`, was the one walking the corpus — SQLite drove from `documents_live` and
probed `doc_grams_by_doc` once per live document, so the cost of a short query grew with the archive
for a posting list one row long. Measured on the real `Catalog` at 3 / 17 / 65 live documents, with a
gram exactly one document holds: **33 → 131 → 467 VM steps** for the old join, **19 → 19 → 19** once
`GRAMS_LOOKUP_SQL` pins the loop order with a `CROSS JOIN` (a ×21.67 corpus, ×14.15 the work, ×1.00
after). The rows are identical, and no index was added: the primary key already serves the lookup —
`doc_grams_by_doc` is the delete's, and it stays the delete's. `measure_lookup_walk()` in
`benchmarks/gram_index_probe.py` carries both arms (before and after, plan text and `vm_steps`
counted at granularity 1) in `benchmarks/results-gram-index.json`, and ADR-0028 gains the section
that quotes it. Three tests: the plan and answer of the shipped statement, the source guard that
`_gram_rowids` executes the constant rather than a copy of it, and the ratio itself — each red on its
own mutation (hint dropped; `_gram_rowids` given its own SQL; the artifact's after arm planned as the
old join). Suite: the probe file **11 → 16 tests, all passing**.

**Added: the layout half has the drift guard the index half already had.** `test_the_artifact_layout_has_not_drifted` re-measures the 50-document shape in the suite and compares `a_current`'s bytes to `benchmarks/results-gram-index.json` within one page (4096 B), the same tolerance `test_the_artifact_index_cost_has_not_drifted` uses for the index. The gap was real: `test_the_adr_quotes_the_artifact_and_not_the_other_way_round` only holds the ADR to the JSON, so the two could go stale together and stay green — which is what the layout half did for weeks before the hash-seed finding. The guard is red with the artifact's byte figure edited to the previous one-hash-seed value (1,478,656 B against a measured 1,548,288 B: 69,632 B, seventeen pages) and green on the committed artifact. Suite in this sandbox **870 passed / 39 failed / 16 skipped** against **869 / 39 / 16** without the change, the same 39 environment failures (missing optional packages) on both sides; the probe file alone is 11 tests.

**Fixed: the probe's layout half is reproducible, and ADR-0025's ratios are re-quoted to what the
sorted layout actually costs.** The previous entry found that `measure_shape` fed SQLite a set's
iteration order, so page fill followed `PYTHONHASHSEED`; it left the fix to a later commit because
it moves every surface that quotes the ratio. This is that commit, and it is one sort plus the
re-measure and the re-quote, together: `measure_shape` sorts its pairs exactly as
`measure_index_cost` already did, and `test_the_layout_half_is_reproducible_too` runs three hash
seeds in subprocesses and fails if the bytes move again (it is red with the sort removed —
1,495,040 B vs 1,499,136 B on the 50-document shape). The sorted layout is **larger**, so the
corrected curve is the worse one: **3.32× → 6.92× → 13.72×** the stored payload, from
81,920 / 1,548,288 / 3,067,904 B (was 3.15× / 6.61× / 13.29×, from 77,824 / 1,478,656 / 2,973,696 B
— one hash seed's outcome). The best packing goes 2.66× → 2.82× on the single document, 2.95× →
2.98× on the small corpus and 7.49× → **7.27×** where bigrams recur, and the packing finding gets
sharper rather than weaker: a 32-bit hash saves 2–15 %, a 4-byte BLOB 10–16 %, and the inverted
index's 2.24× on 50 documents becomes 2.32× while its loss on one document narrows from 24 % to
13 %. ADR-0025's table and findings, ADR-0024, ADR-0028, the ADR index, `README.md`,
`docs/DECISIONS.md`, `docs/PATH_TO_V1.md` and `docs/NEXT_SESSION.md` all carry the new figures in
this commit, and the two historical entries above are corrected in place rather than left claiming
a number the probe no longer produces. The ADR-0028 `index_cost` block does not move at all — it
was the stable half, and it still measures 90.00 / 88.10 / 87.85 %. Suite **901 passed / 7 failed /
16 skipped** against **901 / 7 / 16** before the change, the same seven environment failures
(`test_doctor_cli`, `test_offline`) on both sides.

**Changed:** the index ADR-0028 added now has a price, and it is not small. The ADR said
`doc_grams_by_doc` "costs space" and declined to say how much — the same defect P3.8 was raised
about, a cost in a document with no artifact behind it. `benchmarks/gram_index_probe.py` gains
`measure_index_cost()`, which builds the shipped table shape (`PRIMARY KEY (gram, doc_id)`,
`WITHOUT ROWID`) and weighs the index against it in pages, and the artifact gains an `index_cost`
block per shape: **73,728 B against 81,920 B (90.00 %)**, **1,363,968 B against 1,548,288 B
(88.10 %)**, **2,695,168 B against 3,067,904 B (87.85 %)** for ADR-0025's three shapes — about
13 B per row against the table's 14. **That is close to a second copy of the table, not a small
entry per row**, and the cause is the key: a `WITHOUT ROWID` table has no rowid to point at, so the
secondary index carries `(gram, doc_id)` itself. The delete fix was still the right trade — the
write was the unbounded half — but ADR-0028 now states the price instead of asserting it, and names
the alternative if it is ever refused (a rowid table, whose index would store 8 bytes a row) rather
than dropping the index and returning the delete to a scan.

**Found while measuring it: the probe's layout half is not reproducible.** `grams_of` returns a
set, so insertion order follows the process hash seed and reaches SQLite's page fill — the same
5,636 rows measure **77,824 B under `PYTHONHASHSEED=0` and 81,920 B under `PYTHONHASHSEED=1`**
(measured 2026-12-13). ADR-0025's committed figures are one hash seed's outcome, and its test pins
them as literals. `measure_index_cost` sorts its pairs, so its bytes are stable, and
`test_the_index_cost_is_the_stable_half_of_the_probe` runs three seeds in subprocesses and fails if
that stops being true. Making the layout half deterministic is the next step and it is not this
commit's: it moves ADR-0025's 3.15×/6.61×/13.29×, which are quoted in the README, the CHANGELOG,
three ADRs and `DECISIONS.md`. Suite **896 passed / 7 failed / 16 skipped** before and **900 passed
/ 7 failed / 16 skipped** after, the same 7 environment failures on both sides; five mutations run
and each went red.

**Fixed:** deleting a document no longer walks the whole `doc_grams` table. `doc_grams` is
keyed gram-first (`PRIMARY KEY (gram, doc_id)`, `WITHOUT ROWID`) — right for every query,
wrong for the one write that filters on `doc_id`, so `_grams_delete`'s
`DELETE ... WHERE doc_id = ?` planned as `SCAN doc_grams` and its cost was the size of the
archive rather than of the document. `_unindex` calls it for every superseded version and
every tombstone, so `add()` on an existing path paid it too. Measured before changing it
(PR #73 named the call, `_grams_delete_scan`, and nothing had measured it): **7 SQLite VM
steps on a 192-row table against 35 on 1,127 rows, for the same 60-gram document** — a 5.9×
corpus, 5× the work. One index, `doc_grams_by_doc`, makes the statement plan as
`SEARCH doc_grams USING COVERING INDEX doc_grams_by_doc (doc_id=?)` and spend **4 VM steps
at both corpus sizes**. It is created at `_create_schema()` and again, unconditionally, in
`_migrate()`, so an archive made before it gains it on the next open with nothing to
re-ingest; **the schema version stays 3**, because an index is not a version.
`benchmarks/compact_rebuild_probe.py` gains `measure_grams_walk()` and the artifact a
`grams_walk` section (`grams_in_table`, `target_grams`, `plan`, `vm_steps` per corpus);
`tests/test_grams_delete_scan.py` adds 11 tests, **five mutations run and each red on its
own test** — no index (7 tests), `... OR 1` (7), a no-op `_grams_delete` (1), index only on
create (1), the measurement reporting the table's count where the document's belongs (4).
ADR-0028. Suite **853 passed / 39 failed / 16 skipped** before and **864 passed / 39 failed /
16 skipped** after, the same 39 environment failures on both sides (no PySide6, and the
egress proxy blocks `test_offline.py`); ruff clean on the new test file.

**Changed:** the compact-rebuild probe now measures `compact()` **as shipped** instead of
simulating the skip it was measuring. `benchmarks/compact_rebuild_probe.py` forced
`_rebuild_index` off with a monkeypatch to answer "would skipping change anything?" — a
fair counterfactual, but the wrong instrument once `compact()` started rebuilding
conditionally: a compaction that had gone back to always rebuilding would have left every
figure in the artifact byte-identical. `measure_shipped()` runs the real `compact()`, with
nothing patched, and records the report the user sees — `stale_postings`, `index_rebuilt`,
`blobs_verified` — beside the answers before and after, plus `live_documents`, which is the
price a rebuild pays in blob decodes. Measured on the three scenarios: `supersede` and
`delete` report `index_rebuilt: false` and decode **none** of their live blobs, while
`blob_lost_then_delete` (the one path where `_unindex` could not name the row to delete)
reports `true` and reclaims it; `verify=True` rebuilds all three, because that is the
store-integrity check and must not be skipped for being unnecessary. No answer changes in
any scenario, and the artifact now carries `shipped` and `shipped_with_verify` sections and
a `the_shipped_policy_matches_the_measurement` flag. `tests/test_compact_rebuild_probe.py`
grows from 12 to 22 tests; **three mutations were run and each went red on its own test** —
`rebuilt = True` (the policy ignored), `rebuilt = False` (the repair dropped) and
`stale = 0` (the measurement faked). Suite **840 passed, 39 failed, 16 skipped** before the
change and **850 passed, 39 failed, 16 skipped** after — the same 39 environment failures on
both sides (no PySide6, and the egress proxy blocks `test_offline.py`'s no-network
assertions); ruff clean on both files.

**Changed:** `compact()` now rebuilds its index only when the rebuild is the one thing
that can repair something — and says which it did. `benchmarks/results-compact-rebuild.json`
had already measured that the rebuild is a **repair, not a requirement** (`_unindex`
removes a document's FTS rows itself on the happy path), but `compact()` still ran it
unconditionally, which decodes the entire live corpus to prove nothing was broken. It now
counts stale postings after the removals — FTS rows whose document is no longer live,
which only the blob-already-gone failure path leaves behind — and rebuilds when that count
is non-zero **or** when the caller passes `verify=True` (the same rebuild, used
deliberately as a store-integrity check: it re-verifies every live blob). The report gains
`stale_postings` (`None` on a dry run, because a dry run removed nothing and so measured
nothing — not `0`), `index_rebuilt` and `blobs_verified`, so a compaction that verified
nothing can never be read as one that verified everything. `lexora db compact --verify`
exposes it. `tests/test_compact_conditional_rebuild.py` adds 5 tests, four mutations red
(stale count ignored, `verify` ignored, rebuild always run, dry run reporting `0`);
the suite was **840 passed, 34 failed, 15 skipped** before the change and **845 passed,
34 failed, 15 skipped** after — the same 34 environment failures on both sides (no
PySide6 installed, and the egress proxy blocks `test_offline.py`'s no-network assertions).

**Added:** a short CJK query is answered from an **index**, not a scan — ADR-0024's
bigram pre-segmentation, the one option the ADR left open. `doc_grams` (schema v3) holds
every unigram and bigram of the case-folded path, title and text of each document the
trigram index holds, keyed gram-first, so a one- or two-character query is a key lookup
whose cost is the size of the ANSWER rather than the size of the corpus — and it cannot
be truncated. The scan stays for exactly the two cases an index cannot answer: a
document the index does not hold yet (an older catalog the backfill has not reached, or
a blob that failed verification), and a needle whose folded form is longer than two
characters (`ß` → `ss`, `ﬃ` → `ffi`). `last_search_truncated` now describes the scanned
part only, so a complete index answer is never reported as partial. A v2 catalog is
backfilled on open, not re-ingested, and `lexora db stats` reports `gram_index`
(`documents`, `grams`, `uncovered`).
**Measured, and the trade is stated:** on a 20,000-character synthetic Zipfian Chinese
document (60,000 canonical bytes, 29,515 stored bytes) the index holds 10,389 grams in
147,456 bytes — 5× the stored payload and 2.5× the canonical text. That is the price of
answering without reading a blob. **Corrected 2026-11-23:** that figure came from an
uncommitted generator; re-measured with `benchmarks/gram_index_probe.py` the ratio runs
3.15× → 6.61× → 13.29× depending on how much the corpus repeats itself (re-measured
2026-12-14 once the probe's layout half was made reproducible: **3.32× → 6.92× → 13.72×**),
and packing the table buys 10–16 % — so it was measured instead of assumed, and the layout stayed
([ADR-0025](docs/ADR/ADR-0025-gram-index-layout.md)).
`tests/test_catalog_tokenizer.py` 24 → 36 tests; the suite was **754 passed, 14 skipped** on the branch and is **765 passed, 3 skipped** on `main` with both language plugins installed (re-measured 2026-11-23 after both PRs merged).
Ten mutations were run — bigrams dropped, the case fold dropped, grams written for prose
documents, grams not dropped on unindex, the index ignored, uncovered documents never
scanned, the backfill skipped, the title left out of the index, the truncation flag
raised for a complete answer, and a folded needle no longer routed to the scan — and
**all ten were caught**. The sweep also found the gram rebuild in `compact()` dead (gram
deletion is exact, unlike contentless FTS, so the table cannot go stale), and it was
deleted rather than covered by a test that could never fail.

**Fixed:** a one- or two-character Chinese query no longer returns a silent zero. The
`trigram` index that Chinese needs (ADR-0024) cannot match a query shorter than three
characters — `公园` is one of the most common query shapes in Chinese and it matched
nothing. `Catalog.search` now falls back, for exactly those queries, to a literal
case-folded scan of the live CJK documents (path, title and text). It is a scan, not an
index, so it is **bounded** to `SHORT_QUERY_SCAN_LIMIT` (1000) documents, and a bounded
answer must not look like a complete one: `Catalog.last_search_truncated` is True when
the bound bit and `lexora db search` prints the partial-answer note on stderr. The match
is literal — `%` and `_` are characters, not wildcards. A deleted or superseded document
is still unfindable, and a blob that fails verification is skipped rather than turning
every short query into an error. The tokenizer's floor is unchanged and still asserted by
asking the index directly; the remaining open work is bigram pre-segmentation.
`tests/test_catalog_tokenizer.py` gains 10 tests (24 in the file); the suite is
**684 passed, 12 skipped**, with one pre-existing failure unrelated to this change
(`test_level_usage.py::test_gui_and_cli_agree_on_the_exit_code_for_a_bad_level` needs the
opt-in `gui` extra). Four mutations were run — dropping the fallback, dropping the case fold, removing the
bound, and dropping the `tokenizer='trigram'` filter — and **all four were caught**.

**Measured, and the decision it was blocking is now answerable:** `compact()`'s
drop-and-recreate of the FTS tables is **repair, not requirement**. `add()` and `delete()`
already unindex every superseded version and every tombstone, so on the happy path nothing
is stale for the rebuild to fix; the rebuild is what reclaims a posting whose blob had
already gone missing when `_unindex` ran (best-effort by design) and what re-verifies every
live blob. `benchmarks/compact_rebuild_probe.py` settles it the way the work item asked —
by comparing the index's answers before a compaction, after a compaction whose rebuild is
skipped, and after one whose rebuild runs, in three scenarios (`supersede`, `delete`,
`blob_lost_then_delete`): **skipping the rebuild changes no answer in any of them**, while
the failure path does leave one stale posting that only the rebuild removes. Two properties
are why a stale posting is unobservable rather than merely unlikely — `search()` joins on
live rows, and `documents.doc_id` is `AUTOINCREMENT`, so a stale rowid is never adopted by a
later document (measured: after a skipped rebuild the next `add()` takes id 3, not the stale
2). `tests/test_compact_rebuild_probe.py` pins both, and **four mutations were run — the
live-row filter dropped, `_unindex` skipping its FTS delete, the rebuild not dropping its
tables, and `AUTOINCREMENT` removed — and all four were caught.** The artifact is
`benchmarks/results-compact-rebuild.json`. The cost half is measured in the same artifact now
(`blob_decodes` per scenario): the `results-compact.json` this note used to point at is
produced by PR #73, which is still open, so there is no such file in the tree.

## 0.2.0a1 — 2026-11-18

**Alpha: not for production data.** Full notes: [docs/releases/v0.2.0-alpha.1.md](docs/releases/v0.2.0-alpha.1.md). No benchmark numbers are claimed — precondition R5 is still unmet.

**Added:** `--language` on `canon` and `pack` (PATH_TO_V1 P3.6). The plugin seam
(ADR-0022) was proven by two languages but reachable only from Python: a plugin could be
imported and called, and nothing a user types could select it. `lexora canon --language hi`
now cleans with the Devanagari rules and `lexora pack --language hi` writes `hi-1` into the
`canonicalizer_version` header field. Two properties are pinned by
`tests/test_cli_language.py`: the default path is **byte-identical** to before (`en` and no
flag produce the same archive bytes, so no existing archive moves), and an unknown id is a
**usage error (exit 2) naming the installed plugins** rather than a traceback. Stated
rather than hidden: a plugin declares a whole-document `canonicalize`, so a plugin path
buffers instead of streaming — documented in `docs/CLI_REFERENCE.md`.

**Fixed:** the version a user reads is the version that shipped. The `release: 0.1.0a2`
cut bumped `pyproject.toml` and this file and left `src/lexora/__init__.py` at `0.1.0a1`,
so `lexora --version` answered `0.1.0a1` — a bug report would have quoted a release that
does not exist. The README badge and `docs/CLI_REFERENCE.md` were further behind, both
still at `0.0.1.dev1`. All four now say `0.1.0a2`, and
`tests/test_readme_claims.py::test_the_version_a_user_reads_is_the_version_that_shipped`
reads the badge and the CLI reference so prose cannot drift unnoticed again.

## 0.1.0a2

- Release cut so the tag describes the code it ships: this is the first release since 0.1.0a1.

All notable changes to the LEXORA project (code **and** documentation) are documented here.
Format loosely follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versioning policy is an open decision ([docs/DECISIONS.md](docs/DECISIONS.md) OQ-9). Releases are **alpha**: the canonicalisation rule table is not frozen, so a 0.x version can change what an archive contains.

## [0.1.0-alpha.1] — 2026-11-09

First installable build. **Alpha: not for production data.** Full notes:
[docs/releases/v0.1.0-alpha.1.md](docs/releases/v0.1.0-alpha.1.md).

Every release precondition is met except **R5, the protocol-scope benchmark** — so the
compression figures in this release are smoke-scope and are labelled as such.

**Added:** exact `.lxz` v0 archives with per-block SHA-256 and a round-trip gate; two codecs
(`zstd` default, `ziptastic` CHCE optional); the queryable archive (`lexora db`) with full-text,
metadata filters, versioning, delete and compaction; PDF text-layer ingestion and OCR as an
external Tesseract plugin; a GUI query view that shells out to the CLI; a language-plugin seam
with English as its first plugin; 736 tests.

**Not in this release:** `.lxdb` (designed, gated behind R5), a second language, encryption.

## [Unreleased]

### Fixed
- 2026-11-23 (**the fleet's verifier, and the meta description I had just made too long**):
  `tools/verify.py` from `drsamonline/audit` runs 44 checks over a repo; lexora now reports
  **0 failed, 9 warnings**, and every remaining warning is either a surface this product does not
  have (no web app, so no service worker or installable manifest) or the screenshot gap below.
  It caught one thing worth recording because **it was mine, from earlier the same day**: the meta
  description I lengthened to name the releases came to **181 characters**, and a search result
  truncates at about 160 — cutting off exactly the half that says *not for production data*. Now
  **156 characters**, with a test that fails if it grows past the limit or loses the warning.
  Also checked against the fleet's licence gate (`tools/licence_check.py`): badge, `LICENSE` and the
  `pyproject.toml` SPDX all agree on PolyForm Noncommercial 1.0.0 — **ok**, no contradiction.

### Fixed (earlier)
- 2026-11-23 (**the fleet's presentation standard, applied** — found by running `drsamonline/audit`'s
  `tools/presentation_audit.py` against this repo, which had never been done): three surfaces were
  short of the standard the rest of the estate is held to, and nothing here checked any of them.
  - **BADGES** — no local badge set. `scripts/badges.py` now draws the six the standard asks for
    (`live`, `tests`, `build`, `licence`, `offline`, `deps`) into `docs/assets/`, in the page's own
    palette, so a page that promises to work offline does not fetch its self-description from an
    image service. The shields.io and CI badges stay: they are live, and a committed SVG cannot
    carry a CI result. **The `tests` badge says `green — see CI`, not a count**, because a static
    count is exactly what `tests/test_readme_claims.py` forbids — the two rules agreed once the
    claim was stated as a condition rather than a number.
  - **SUPPORT** — the landing page printed the UPI VPA but had no `upi://pay` intent link, so the
    one handle a phone can act on was a string it could not use; and the block carried no
    `data-support` marker, so the fleet's audit could not see it. Both fixed.
  - **SHOTS** — **not fixed, and deliberately.** `docs/assets/app-desktop.png` needs the `[gui]`
    extra and a Qt-capable machine (`scripts/gen_screenshots.py` skips without PySide6), and
    `app-mobile.png` would be a *mobile* screenshot of a desktop application. Fabricating one to
    satisfy a checklist is the failure this repository spent the day removing, so the gap stays
    visible in the audit instead.
  `tests/test_presentation.py` (11 tests) holds the parts this repo can check alone: the six badges
  exist, parse, and are current with their generator; the tests badge carries no static count; the
  support block keeps its marker and all six handles; and the UPI link is a link, with an open
  amount and the right payee. Audit result after the fix: **BADGES ok, SUPPORT ok, SHOTS warn** —
  down from three classes of work to one.

### Fixed (earlier)
- 2026-11-23 (**the estate had the binaries all along, and the numbers changed** — ADR-0026,
  REQ-BMK-002, OQ-18): `xz`, `7z`, `brotli` and `ziptastic` were recorded as "absent from the
  environment" for weeks. They are not absent from the estate:
  `drsamonline/heavenzip` → `bin/` ships `ziptastic-1.4.5-linux-x86_64`, `xz` 5.8.4, `7z` 26.05,
  `brotli` 1.2.0 and `zstd` 1.5.4, built by its own CI. Pointed at them, three things changed at
  once:
  - **the ziptastic real-binary test stopped skipping** — and finding out why turned up a bug in the
    test, not the adapter: it looked the binary up with `shutil.which` only, so it skipped on a
    machine configured exactly as README.md says to configure it (`$LEXORA_ZIPTASTIC`). It now uses
    `ziptastic_core.find_binary()`, which honours both. **27 passed, 0 skipped.**
  - **ADR-0026's "not measured" gap closed, and the decision got ten times more interesting.** Every
    candidate was measured on the same 721 KB file, with tool versions recorded: CHCE **207,338 B**
    (0.2876), PPMd via `7z` 208,461 B, brotli q11 244,286 B, `xz -9` CLI 249,208 B, zstd L19
    253,155 B, zstd L9 271,004 B. A selector would pick CHCE — **23.49 % smaller than the shipped
    default**, not the 6.59 % the level-only comparison suggested. Still Proposed, still the owner's.
  - **OQ-18's premise weakened, with a number.** PPMd through `7z` is **0.54 % larger** than the CHCE
    preset on these bytes (208,461 vs 207,338) and ~5.8× faster. "PPMd as the max-recall preset" is a
    *speed* argument, not a size one. The question stays open — one file is not protocol scope — but
    the reason it was open has changed.
  Also: **REQ-BMK-002** now has its first-ever numbers for `brotli q11` and `ppmd-7z`, and
  `scripts/p0_preflight.py` grew `--bin-dir` so a machine with the estate checked out passes the
  `xz`/`7z` checks without system installs. `docs/P0_RUNBOOK.md` §0 says where the binaries come
  from and notes that ADR-0014 pins ziptastic 1.2.0 while the estate ships 1.4.5.
  **Two probe bugs found on the way, both of the "the check lied" kind:** a UnicodeDecodeError while
  reading `7z`'s locale-encoded banner crashed the probe *after* it had written nothing, leaving the
  previous artifact in place and looking current; and the version matcher picked "Unsupported
  command: --version" as a version, because the error text contains the word. Both fixed, both
  guarded by tests that assert the mechanism rather than the instance — and the first version of
  that guard failed **in CI only**, because the runner has `xz` on PATH while this container does
  not. The test now stubs `shutil.which` as well as emptying the bin dir: a test that depends on
  the machine's installed tools is not testing the probe.

### Documentation
- 2026-11-23 (**P0 has commands now, and a preflight** — P7.1): `docs/P0_RUNBOOK.md` is the run in
  order — preflight, corpus, environment, one `harness.py run` per split, artifact verification,
  sign-off — with the failure table for the four ways it can go wrong. `scripts/p0_preflight.py`
  checks the five things that otherwise fail *late*: the corpus is ≥ 1 GiB with every manifest file
  present at the right size and all three splits; `xz` is on PATH (P0.3 wants the CLI row, not
  `xz9-lzma`); `7z` is on PATH (P0.3a's `ppmd-7z` row, the measurement that settles OQ-18); ≥ 2 GiB
  free; and **the machine class differs from `benchmarks/env.json`** — because P0.2 asks for a second
  class, and the same box under a new hostname is a re-run, not a second class. Exit 2 on NO-GO, and
  a JSON report so what the machine was is evidence rather than memory. `--allow-missing-7z` records a
  deliberately smaller claim instead of hiding it. 11 tests, all on the refusals — there is no 1 GiB
  corpus here, so the pass path is tested with a synthetic one and the binary checks stubbed.
  Before this, P0 was a list of conditions with no commands: it could only be assembled by reading
  three documents and guessing at seven harness subcommands.

### Documentation (earlier)
- 2026-11-23 (**the cost-based selector is designed, measured, and left to the owner** — REQ-CMP-003,
  [ADR-0026](docs/ADR/ADR-0026-cost-based-selection.md), **Proposed**): `COST_MODEL.md` rule 2 says
  *argmin of total serialized bytes per block*; `.lxz` v0 carries **one** `codec_id` (ADR-0007 frozen),
  so per-block selection is a v1 format and not a policy change. The ADR proposes a whole-archive trial
  behind `--select`, costed by the REQ-CMP-004 auditor rather than by payload alone, ties broken by a
  fixed priority, losers recorded, and the **default unchanged** — a default that silently costs 6× the
  time would be a regression dressed as a feature.
  **Measured before deciding** (`benchmarks/selector_probe.py` → `results-selector-probe.json`): on a
  721 KB slice the only comparison v0 can make without an external binary is level against level, and a
  selector would pick **level 19 — 6.59 % smaller for 6.0× the time**. The candidate it *cannot* compare
  is the one that matters most: ziptastic's binary is absent here, and the probe records that as *not
  measured* rather than estimating it. **Nothing is implemented** — by this project's own rule an
  implementation does not start from a Proposed ADR, and REQ-CMP-003 stays open with this as its design.

### Added
- 2026-11-23 (**Gujarati ships, and its rule is not a copy of Hindi's** — REQ-CAN-005):
  `packages/lexora-lang-gu` is the fourth language plugin (`gu-1`, `unicode61`, OCR `guj`), so the
  requirement that names *Devanagari and Gujarati* is finally met by two implementations rather
  than by a sentence. Installs the same way the other two do and appears in `lexora doctor`:
  `en (lexcan-0.1), zh (zh-1, trigram), hi (hi-1), gu (gu-1, unicode61)`.
  **The finding is that the rule does something different here.** Devanagari's NFC earns its keep
  by *composing*: its nukta letters (U+0958–U+095F) are composition exclusions, so two byte
  spellings collapse to one. **Gujarati has no precomposed nukta letters at all** — Unicode 15.0
  defines **zero** canonical decompositions anywhere in U+0A80–U+0AFF, and a test asserts that
  rather than trusting the prose. Gujarati's NFC win is *canonical ordering*: nukta (ccc 7) sorts
  before virama (ccc 9), so `ક` + virama + nukta and `ક` + nukta + virama converge. Same
  consequence — one word, one archive, one search hit — reached by a different mechanism, and a
  plugin that copied Hindi's rationale would be claiming a saving this script cannot make.
  ZWJ/ZWNJ preserved, digits untouched, no legacy-font transcoding (stated as out of scope, since
  Terafont/Shree Lipi text is not Unicode text). 15 tests, including the readability-without-the-
  plugin subprocess check. `REQ-CAN-005` moves from **Partial** to **Met**.

### Added (earlier)
- 2026-11-23 (**the cost model now closes against the file, exactly** — REQ-CMP-004):
  `benchmarks/cost_audit.py` decomposes an `.lxz` into the model's terms and requires the sum to
  equal the file size with **no tolerance**: 128 B header + Σ compressed payload + 56 B per-block
  index entry + 40 B trailer, with side tables, dictionary and residual reported as zero because v0
  carries none. Measured on a one-block archive: **287 B, unaccounted 0.**
  The two mistakes it exists to catch are both flattering, which is why they survive review —
  charging the index entry to `blockMetadata` *and* `indexContribution` makes the accounting 56
  bytes per block **larger** than the archive (the codec looks better than it is), and forgetting
  the 40-byte trailer makes it **smaller** (it looks like a saving). Both are pinned by tests, and
  a byte inserted between the index and the trailer is reported as unaccounted rather than
  absorbed. 11 tests. **Scope:** this audits the counting, not the choosing — the argmin over
  candidates is REQ-CMP-003 and is still open.

### Added (earlier)
- 2026-11-23 (**two requirements closed, and one of them closed honestly**, REQ-EXP-002 + REQ-RES-003):
  - **`benchmarks/lineage_audit.py`** — a learned structure may be induced from the training split
    and nothing else. It refuses any build input the manifest does not place in `train` (a held-out
    file, or a file the manifest cannot place, is a refusal rather than a pass) and records every
    input's SHA-256 beside the dictionary's. A verbatim leak probe backs it up. **The limit is
    measured and stated:** a dictionary trained on nine samples where one was held out came back
    with **no** 24-byte run of that document in it — zstd's trainer keeps what it judges
    representative — so the probe cannot be the control and the input record has to be. That
    finding is a test, not a footnote.
  - **`tests/test_offline.py`** — REQ-RES-003's network-disabled smoke test, which did not exist.
    Every user-facing verb runs in a child process whose socket constructor is replaced *before*
    `lexora` is imported: canon → pack → verify → unpack byte-identical, then db init/add/search/
    stats and doctor. A control test proves the guard blocks `socket.socket()`,
    `create_connection` and `urlopen` — a network guard that does not guard produces green ticks
    and no evidence, so the guard is tested like anything else.
  - 14 tests. `PRODUCT_REQUIREMENTS.md` and `REQUIREMENTS_TRACEABILITY.md` updated: the open list
    drops from nine requirements to seven.

### Fixed
- 2026-11-23 (**the requirements register claimed a project that no longer exists**):
  `docs/PRODUCT_REQUIREMENTS.md` said **"Not started" for all 35 requirements** and
  `docs/REQUIREMENTS_TRACEABILITY.md` left every Implementation, Test and Evidence cell empty,
  both on the premise that "no code exists yet" — six weeks after ingestion, canonicalization, the
  `.lxz` container, the query archive, OCR, three language plugins and the GUI had shipped with
  tests. All 70 cells reconciled against the module and the test that actually implement each
  requirement. The statuses are deliberately conservative and each names its evidence: **Met**
  where a named test or artifact exists, **Partial** where half the requirement holds and the
  unmet half is stated in the same cell, **Open** where nothing verifies it. The honest picture
  that fell out: the open items are **REQ-CMP-004** (cost accounting audited against a real
  archive), **REQ-CMP-003** (selection by cost rather than preset), **REQ-BMK-003** (an ADR-0001
  verdict — gate G2), **REQ-CAN-007** (the cleaning rate — instrument built, sample unreviewed),
  **REQ-EXP-002** (dictionary lineage audit), **REQ-RES-003** (offline smoke test), **REQ-CAN-005**
  (Gujarati has no plugin), **REQ-RES-001** (one machine class), and **REQ-CAN-006** (nothing is
  corrected, so nothing is confidence-gated). Both registers are now in the drift guard, so a
  status that cites a module or a test that does not exist fails the build.

### Fixed (earlier)
- 2026-11-23 (**the three ratios were three runs, and one of them had no artifact**): `README.md`
  quoted the shipped default as **0.3352** on "172 files / 78.6 MiB", the register gave **0.3367**
  for "the same" default on "746 MB, 172 files", and `ADR-0015` backed 0.3352 with a byte count —
  three numbers, no way for a reader to tell which run any of them belonged to. Recomputing from
  the committed artifacts settled all three: **0.3367 is revision 4's heldout-only first cut**
  (17 files / 12.1 MiB, 2 reps, `results-r4-smoke.json`); **0.3360 is revision 5's all-splits run**
  (184 files / 80.4 MiB, 3 reps, `results-r4-{train,validation,heldout}.json`, whose
  `benchmark_revision` field reads **5** although the file names say `r4`); and **0.3352 has no
  surviving artifact** — revision 5 reused revision 4's file names and overwrote it, so the figure
  is **withdrawn from the README rather than carried forward**. "746 MB" was never that run's size.
  The README now quotes revision 5 with its three artifacts named; the register prints each figure
  with its own revision; `R4_SMOKE_DRAFT.md` gets an appended correction (historical entries are
  never rewritten); `ADR-0015` says whose ratio its 0.3352 is (the zstd-9 *baseline* on the CHCE
  smoke corpus, not LEXORA's default). `scripts/check-benchmark-claims.py` now keys on
  `(system, revision)` — the ambiguity was never the number, it was the missing revision — and
  **CI runs it with `--strict`**, so this cannot silently rot again.
  `tests/test_benchmark_claims.py` recomputes every published ratio from the artifacts.

### Changed
- 2026-11-23 (**the gram index keeps its layout, and the 5× figure becomes a curve**,
  [ADR-0025](docs/ADR/ADR-0025-gram-index-layout.md), resolves P3.8): P3.8 asked for a packed-hash
  form of `doc_grams`. It was measured instead of built, and the measurement said no.
  `benchmarks/gram_index_probe.py` builds five layouts over identical data and reports real page
  usage from `dbstat`: hashing the gram to 32 bits saves **2–15 %**, storing it as a 4-byte BLOB
  saves **10–16 %**, and an inverted index saves **2.32× where documents share bigrams** while
  being **13 % larger on a single document** (re-measured 2026-12-14). The cost is row count, not gram width — 14 bytes a row for
  a 4-byte gram. So the layout stays, nothing migrates, and no stored byte changes.
  **The number this replaces was the problem:** "5× the stored payload" came from a generator
  nobody committed, and re-measuring showed it is one point on a curve — **3.15× for one document,
  6.61× for 50, 13.29× where bigrams recur across 500** (corrected 2026-12-14 to
  **3.32× / 6.92× / 13.72×** once the layout half of the probe was made reproducible). A figure with no artifact behind it could
  not be re-derived, checked or corrected; now it can, and
  `benchmarks/results-gram-index.json` is the artifact.
  Five tests, including one that fails if the ADR and the artifact ever disagree.
  **Recorded, not rejected:** the inverted index is the only layout that reduces this materially
  and it wins exactly when a real archive's shape applies — revisit it when P0 has a real corpus,
  with this probe as the baseline.

### Added
- 2026-11-23 (**the cleaning-error rate has an instrument**, P3.5 / REQ-CAN-007, [ADR-0004](docs/ADR/ADR-0004-cleaning-error-metric.md)):
  `benchmarks/cleaning_audit.py` implements the metric the ADR accepted a year of decisions ago and
  nothing measured — a seeded stratified sample, a review worksheet a human fills in, and a score
  with the point estimate *and* the 95 % cluster-bootstrap upper bound the requirement asks for.
  It **refuses** rather than guesses: exit 2 on a language with fewer than 200 documents, on any
  blank verdict, or on a sheet with no denominator. `selftest` proves the instrument on a synthetic
  sample where the truth is known by construction — 400 documents, 9,740 changes, 0 incorrect,
  **0.0 %, and labelled synthetic in the report itself** — and a test monkeypatches an over-eager
  canonicaliser (strips ZWJ/ZWNJ, expands ligatures, trims trailing whitespace) to assert the
  instrument reports **FAIL**. **No cleaning-error rate exists for the real corpus**; that needs
  two human reviewers, and saying so is the point.
  Recorded because it nearly became a false number: the first version diffed whole documents and
  reported **20.4 % on a canonicaliser that had made no incorrect change** — repetitive text has
  many valid alignments and SequenceMatcher chose one that swallowed a correct passage. Diffing
  line by line fixed it; the bug and the fix are both pinned by tests.
  `docs/CLEANING_AUDIT.md` is the protocol; `docs/templates/CLEANING_REVIEW_WORKSHEET.md` is what a
  reviewer reads. 15 tests.
- 2026-11-23 (**the GUI's notices now travel with the distribution**, P2.4 / R3 obligation):
  the `[gui]` extra takes PySide6 under LGPL-3.0-only, and until now the obligations were
  *described* in `NOTICE` while the texts themselves lived nowhere in the package. Now the
  canonical **LGPL-3.0 and GPL-3.0 texts ship inside the wheel** (`lexora/gui/notice_texts/`,
  declared as package data, read through `importlib.resources` so a wheel, a zip and a checkout
  behave alike); the Qt/PySide6 source pointer and the `Required Notice:` line appear in the
  **About view**, which stays Qt-free; and `python -m lexora.gui.notices` prints the notice and
  both texts on any install. The GPL text ships because LGPL-3.0 is written as additional
  permissions on top of GPL-3.0 and incorporates it by reference — shipping the LGPL alone
  points the reader at a licence they do not have. `tests/test_gui_notices.py` (10 tests) pins
  the SHA-256 of both texts, because a licence text quietly edited is worse than a missing one.
  The texts were taken from the SPDX licence list, not typed from memory. **Verified rather
  than assumed:** a wheel was built, the texts were found in it, and they were read back from
  an installed copy.
- 2026-11-09 (**the second language, and a provenance field that no longer lies**, [ADR-0023](docs/ADR/ADR-0023-plugin-provenance.md)):
  - **`packages/lexora-lang-hi`** — Hindi (Devanagari) as a *separate distribution*, registered through the `lexora.languages` entry point. It is deliberately not in `lexora/languages/`: the proof that the seam is a seam is that the core did not change to admit it. `doctor` now reports `hi (hi-1, unicode61)`.
  - **Rule HI-R01 = NFC.** Devanagari nukta letters (क़ ख़ ग़ ज़ ड़ ढ़ फ़ य़, U+0958–U+095F) are Unicode *composition exclusions*, so one word has two byte spellings in the wild; NFC settles both and puts combining marks in canonical order. ZWJ/ZWNJ are untouched (REQ-CAN-005), and digits/spellings are not transliterated.
  - **`container.pack()`/`pack_stream()` take `canonicalizer_version`**, so a plugin's provenance actually reaches the 16-byte header field ADR-0022 said it would. The default is the old label, and a test asserts the default output is byte-identical — no existing archive is rewritten. A non-ASCII or over-long label is refused with `ContainerError`.
  - **Readability without the plugin is tested, not claimed**: an `hi-1` archive is decoded in a subprocess where `lexora_lang_hi` cannot be imported and `langapi` reports no `hi`.
  - 17 new tests (`tests/test_language_hindi_plugin.py`); one existing test corrected — it asserted `hi` was *absent*, which fails on exactly the machines that installed the plugin.
  - **Still missing:** the CLI has no `--language` flag (P3.6), and the catalog still hardcodes `unicode61`.

### Earlier
- 2026-11-07 — Session 76 (**PDF ingestion — and the AGPL question removed rather than answered**, [ADR-0017](docs/ADR/ADR-0017-pdf-engine.md)):
  - `src/lexora/ingest.py`: `.txt`/`.md`/`.csv` contribute their bytes, **`.pdf` contributes its text layer**, and `lexora db add` consumes both — so a PDF lands in the queryable archive with full-text search and metadata filters.
  - **pypdf (BSD-3-Clause) rather than PyMuPDF (AGPL-3.0)**, as the optional `lexora[pdf]` extra. ADR-0009 had flagged PyMuPDF as needing its own ADR before it could become a dependency; choosing a permissive engine removes that question instead of accepting a copyleft obligation. The cost is recorded: slower, weaker on hard layouts, no OCR.
  - **Provenance per document** (REQ-ING-004): `mode`, `engine`, `engine_version`, `pages`, `pages_without_text`, `text_sha256` — all filterable (`db search --filter mode=pdf-text-layer`). Explicit `--meta` wins over provenance.
  - **A scanned PDF is refused with OCR named and nothing archived** (REQ-ING-003's graceful-skip half); a mixed PDF keeps its text pages and reports the rest.
  - `--encoding` added for text files; `--no-canon` is now documented as text-only.
  - 15 tests, with PDF fixtures **generated from raw PDF syntax in the test file** — a fixture built by the library under test would pass even if extraction were broken.

### Added
- 2026-11-07 — Session 75 (**one document for the remaining work** — [docs/PATH_TO_V1.md](docs/PATH_TO_V1.md)):
  - **v1.0 defined as six testable conditions** (ingest, exactness, a measured claim, one queryable file, a GUI, a release) rather than a mood.
  - **The work ordered P0–P6 by dependency**, each item with its blocker and its definition of done: P0 close gate G2 → P1 `.lxdb` → P2 GUI → P3 PDF/OCR ingestion → P4 correctness debt → P5 documentation debt → P6 release.
  - **A do-not-forget register** for the decisions that would be cheap to lose: CHCE stays a preset; `.lxdb` deliberately not built yet; GUI is a CLI client; the measured-dead preprocessing ideas; CAN-R01's deliberate size cost; the index's 7 %; and the fact that multilingual and PDF/OCR are still unbuilt.
  - Wired into README, `docs/index.md`, STATUS, `NEXT_SESSION.md` and ROADMAP so it is reachable from every entry point, with the rule that it wins on sequencing while accepted ADRs win on decisions.
  - `ROADMAP.md` milestone statuses corrected (M2 in progress with R4/R5/R6; M5 direction decided, no bytes).
  - PRs #18 and #19 merged first, so the plan describes `main` (`bc6e58b`).

### Added
- 2026-11-07 — Session 74 (**protocol-shaped run: CHCE reproduces in every split; `.lxdb` shape proposed, not built**):
  - **R6** — all three splits, 3 reps, six systems, leak audit clean, at 5.9 MB of Gutenberg text. `lexora-chce` measures **−19.36 % vs `lexora19`** and **−18.51 % vs `xz -9`**, with `chce-raw` at −18.81 %; stored sizes are byte-stable across reps for every system. Two corpora now agree to within 1.2 points (smoke −19.75 %, R6 −18.51 %), and the ordering holds in train, validation and heldout. `lexora19` still measures +1.05 % against `xz -9`, i.e. v0 is still slightly worse than xz exactly as published.
  - **It does not close G2**, and is not published as a revision: 5.9 MB of a 1.054 GiB snapshot, one machine class, `xz9-lzma` rather than the CLI, no sign-off. The gap is now environmental, not analytical.
  - **[ADR-0013](docs/ADR/ADR-0013-lxdb-layout.md) — Proposed, no byte layout**: the single-file `.lxdb` shape and the mutation model, answering the owner's "can `.lxdb` replace SQLite?" with a measured basis — a serialised SQLite index image compresses to **27 %** of its raw size and opens in **10 ms**, so the index can live inside the file. Mutation: **append payload, rewrite index, commit by superblock flip**; a full-file rewrite would cost 35–40 min per edit at CHCE speed, and in-place page updates would mean hand-writing SQLite's B-tree layer.
  - Artifacts: `benchmarks/results-r6-{train,validation,heldout,summary}.json`, `docs/R6_PROTOCOL_SHAPED_2026-11-07.md`.

### Added
- 2026-11-07 — Session 73 (**`lexora db` — the archive becomes queryable**, [ADR-0016](docs/ADR/ADR-0016-queryable-archive.md)):
  - **SQLite is the index, lexora is the payload store.** A catalog is `catalog.sqlite` plus content-addressed `.lxz` blobs. Metadata columns are filterable with SQL, document text is full-text searchable, and `get` decodes only the document you asked for. **No new format bytes** — the `.lxdb` layout stays gated behind G2 as ADR-0010 requires.
  - Seven verbs: `db init / add / search / get / delete / compact / stats`. `add` canonicalises by default and re-adding the same path makes a new version (the old one is superseded and drops out of queries at once). `compact` is the only lossy operation and reports exactly what it removed.
  - **Measured, not assumed:** on 19 Gutenberg books (19.4 MB canonical) the payload is 6.5 MB (ratio 0.335) and the index 1.48 MB — **7.6 % of text**. The naive version that stored the body inside FTS5 measured **421 % of payload**; contentless FTS5 at `detail=column` was chosen over `detail=full` (38 %) because positions are not worth 32 points of text. Phrase/NEAR search is therefore unavailable, and the docs say so.
  - Query **0.34 s**, retrieval **0.47 s**; identical content is stored once; every returned byte is decoded and checked against its blob SHA-256 before it is handed back.
  - New: `docs/QUERY_ARCHIVE.md` (user guide), 21 tests in `tests/test_catalog.py` — including stale reads, corrupted blobs, a blob shared by two live documents, and FTS queries a user can type. Two of those tests caught real bugs during development (orphan detection counting dead rows; an FTS fallback that could itself raise).
  - **Not done: the GUI.** It is the top item on the next card; the CLI surface above is its backend contract per ADR-0011.

### Added
- 2026-11-07 — Session 72 (**the benchmark harness can now measure CHCE**):
  - `chce-raw` and `lexora-chce` registered as harness systems, so the protocol-scope comparison ADR-0015 requires is one command: `--systems lexora,lexora19,zstd19,xz9-lzma,lexora-chce`. `chce-raw` is the backend alone (comparable to `zstd19`); `lexora-chce` is canon + `.lxz` with CHCE (comparable to `lexora19`), so the difference between those two rows is the backend and not the pipeline.
  - Availability is an explicit skip naming `$LEXORA_ZIPTASTIC`, never a stub — a CHCE number produced without the binary would poison the register.
  - Verified end-to-end on 5 files / 5.8 MiB: `lexora-chce` **0.2227** vs `lexora19` 0.2838 (**−21.55 %**) vs `zstd19` 0.2856, with `chce-raw` 0.2225.
  - 5 new harness tests, including a totality invariant over the whole registry (every requested system lands in exactly one of run/skipped). The first edit of `_available_systems` had reintroduced the Session-62 silent-drop bug via a stray `continue`; it was caught before commit and is now structurally untestable-for.

### Changed
- 2026-11-07 — Session 72 (**owner decisions recorded: codec policy, and R4/R5 published**):
  - **[ADR-0015](docs/ADR/ADR-0015-codec-policy.md) — codec policy, accepted by explicit owner decision; OQ-16 closed.** `zstd` stays `DEFAULT_CODEC`; CHCE is the documented **max-ratio preset** (`--codec ziptastic`). The ADR records why the better-ratio codec is *not* the default: a base install must not require a platform-specific external binary, a default that silently costs 30× the encode time is a bad first impression, and the evidence is smoke scope. Changing the default later should fail that ADR's review, not just a test.
  - **R4 and R5 published** under owner sign-off. The scope label was *not* upgraded with it: corpus size, all three splits and 3 reps are met, but a second machine class (REF-4G) and `xz` via the CLI are not, and R5 measured a 184-file / 80.4 MiB subset of the 1.014 GiB corpus — so the revision publishes as a revision and still carries **no ADR-0001 verdict**. `R4_SMOKE_DRAFT.md` keeps its historical filename so existing links stay valid.
  - **`IMPLEMENTATION_MATRIX.md`**: REQ-CMP-002 no longer describes a zstd-only codec — it names `codec_registry.py` and both implementations, with the tests covering dispatch and every adapter failure mode.
  - **`docs/index.md`**: still claimed "no LEXORA-vs-baseline results exist", false since Session 60. Now carries R4/R5 with their numbers, links the CHCE measurement and the audit, and lists ADR-0014/0015.
  - No code touched; suite unchanged at **541 passed, 1 skipped**.

### Added
- 2026-11-07 — Session 71 (**CHCE measured on this project's own corpus — the effect transfers, and is larger on prose**):
  - The ADR-0014 default question could not be answered on ziptastic's Silesia numbers. It can now: on **19 Gutenberg texts, 19.4 MB of canonical bytes**, with every codec on identical input and every CHCE frame decoded and compared before its size was counted, **CHCE is −19.75 % vs `xz -9`** and −27.67 % vs zstd-9 — smaller on **19 of 19** files, per-file range −16.40 % to −21.61 %.
  - Throughput on the same sample: CHCE **0.50 MiB/s**, `xz -9` 1.08, zstd-9 15.9. The ratio is bought with time, as documented.
  - **No build machine was needed after all**: ziptastic ships a prebuilt `ziptastic-1.2.0-linux-x86_64` release, checksum-verified against its own `SHA256SUMS`. The previously-skipped real-binary test now passes (541 passed, 1 skipped with the binary on PATH; 540/2 without).
  - End-to-end through the CLI on a 3.3 MB document: `pack --codec ziptastic` → 742,139 bytes vs 1,052,408 for zstd-9 (−29.5 %), `verify` OK, `unpack` byte-exact, `inspect` reporting `codec ziptastic-1`.
  - New: [docs/CHCE_SMOKE_2026-11-07.md](docs/CHCE_SMOKE_2026-11-07.md) and `benchmarks/results-chce-smoke.json` (per-file rows, binary checksum, corpus list, environment). OQ-16 updated with the evidence and a recommendation — **zstd stays the default**, CHCE stays the documented max-ratio preset, because flipping it would make an external binary mandatory on smoke-scope numbers. An ADR-0001 verdict still needs the protocol-scope run on the R4/R5 corpus.

### Added
- 2026-11-07 — Session 70 (**second codec: ziptastic (CHCE) behind a codec registry** — [ADR-0014](docs/ADR/ADR-0014-ziptastic-codec.md)):
  - **`--codec {zstd,ziptastic}`** on `pack` and `batch`. `ziptastic` selects CHCE, which measures **−11.83 % vs `xz -9`** on a text-heavy 10-file Silesia subset (ziptastic's own numbers) — the ratio lever the R5 result said tuning zstd could not provide. It runs at 0.3–0.6 MB/s, so it is opt-in; **zstd stays the default** and a default `pack` is byte-identical to before (asserted by a test).
  - **`src/lexora/codec_registry.py`** — one mapping from CLI name to header `codec_id` to implementation. `container.py` no longer names a codec anywhere; an unknown id is still a hard `E-CMP-006` refusal, so older readers refuse new-codec archives rather than guessing.
  - **`src/lexora/ziptastic_core.py`** — a shell-out adapter against the documented CLI contract (`ziptastic c -9` / `d` as stdin→stdout filters, `CHCE` magic, serial path only so determinism holds per pinned binary). No silent fallback: a missing binary fails with guidance naming `$LEXORA_ZIPTASTIC` and `--codec zstd`.
  - **`lexora doctor`** now reports the ziptastic binary as INFO (absent is not a fault — zstd is the default).
  - **`docs/AUDIT_2026-11-07.md`** — the audit this came from: four findings with evidence, plus the correction that the −11.83 % headline is a subset whose two largest files (`webster`, `mozilla`) are unmeasured.
  - 27 new tests (26 passing + the real-binary skip). Suite **514 → 540 passed**, 2 skipped (the new skip is the real-binary round trip; the binary is not vendored and cannot be built here).

### Fixed
- 2026-11-07 — Session 76 (**a search that silently returned nothing**): `lexora db search` on a hyphenated query such as `self-attention` matched zero documents against text full of the word. FTS5 reads the hyphen as a syntax error, and the fallback quoted the whole query as a phrase — which cannot match on a `detail=column` index, because phrases need positions. The fallback now retries as word tokens ANDed (`self AND attention`), handles the single-token case separately, and no longer attempts phrases at all, since on this index they cannot work. Found on a real 15-page paper, not by a fixture; two regression tests added, including one asserting that `self-referential` does *not* match.

### Fixed
- 2026-11-07 — Session 70 (**four defects found by audit, all fixed**):
  - **The GUI's codec defaults were still level 19** (`AppService.run_compress`, `run_pack`) while library, CLI and `DEFAULT_SETTINGS` all said 9 — the exact drift ADR-0012 was written to end, missed by a regression test that only inspected `DEFAULT_SETTINGS`. Now `DEFAULT_LEVEL`, with a test that reads both signatures.
  - **zstd was hard-coded in five places** (the id written into the header, the reader's accept-list, and three literal frame-magic checks), so "the container is codec-agnostic" was true of the layout and not the code. Now the registry, with per-codec magic.
  - **`unpack --block N` mislabelled its errors as "block 0"** — the loop enumerated the selected list rather than the archive's indices, in exactly the case the flag exists for. Now absolute indices, with a regression test.
  - **Recorded, not fixed: the header's `codec_id` says `zstd-raw-l19` while the default level is 9**, so every default archive names a level it did not use and level 9 vs 19 are indistinguishable. It is a frozen format field (ADR-0007), so it needs an ADR and a rename window — options are in the audit.
 (**CI was red on every push — and the landing page still described a prototype from ten sessions ago**):
  - **`pytest -q` in CI failed collection with 9 errors** (`ModuleNotFoundError: No module named 'benchmarks'`). Root cause: `pytest` does **not** put the working directory on `sys.path` — only `python -m pytest` does — and the harness suites import `from benchmarks import corpus`. Every local run used `PYTHONPATH=src python3 -m pytest`, which masked it completely. Fixed by pinning `pythonpath = ["src", "."]` in `pyproject.toml`, so the suite imports the same way however it is launched.
  - **A second instance of the same bug**: five GUI parity tests compared GUI bytes against a `python -m lexora.cli` **subprocess** that could only import the package if it was installed. They passed after `pip install -e .` and failed on a bare `pytest`. The child now receives the source tree on `PYTHONPATH` explicitly, so the suite is green installed or not.
  - **A regression test pins the config**: `test_pytest_config_makes_the_harness_importable` reads `pyproject.toml` and fails if either `pythonpath` entry is removed.
  - **Landing page (`docs/index.html`) brought up to date**: "Phase 1 prototype" → **Phase 1 complete, Phase 2 in progress** (meta/OG/Twitter descriptions, hero, FAQ, footer); **five subcommands → nine**, named; the benchmarks section no longer says "no validated LEXORA-vs-baseline result yet" — it now reports the **R5** figures (LEXORA 0.3101 vs zstd-19 0.3120 vs xz-9 0.3077, smoke scope, labelled as such), with the **per-file table rebuilt from the R5 artifacts** (9 files across all three splits, three systems) and the ratio bars and preview mock updated to match. FAQ Q02 now states plainly that LEXORA is smaller than zstd-19 and larger than xz-9.
  - The "CI is paused" wording was removed from the page: CI runs on push again, and the local gate is documented alongside it.
  - Suite **502 → 503 passed**, 1 skipped.
- 2026-10-29 — Session 68 (**documentation reconciliation — twenty sessions of drift, audited and fixed**):
  - **Test counts corrected everywhere they were wrong** (192 → **502 passed, 1 skipped**): STATUS.md (2 places), PROGRESS.md (2), README badge, docs/index.html (badge + code sample), TASK_BREAKDOWN's gate snippet. Test-file count 8 → **23**.
  - **Corpus figures corrected**: README, RELEASE_NOTES, NEXT_SESSION, FORMAT_LXDB's G2 row and the R4 draft all described a 587–746 MB corpus; the snapshot is **2395 files / 1.054 GiB** and the ≥1 GiB requirement is **met**. FORMAT_LXDB's G2 stays "not met" but now for the honest reason: the size half is satisfied, a protocol-scope run and owner sign-off are not.
  - **IMPLEMENTATION_MATRIX reconciled — the worst offender.** Thirteen requirements that are implemented and tested (canonicalization CAN-001…004, round trip CMP-001, codec CMP-002, selection CMP-003, accounting CMP-004, bounded decode CMP-005, unknown-ID refusal CMP-006, format FMT-001, hostile-archive safety SEC-001) said "planned — absent / Not started". Each now carries its real module path and the test evidence that closes it; the twenty genuinely unstarted rows (ingest, OCR, tokenizer, encryption, Devanagari vectors) are untouched.
  - **ADR register completed**: DECISIONS.md was missing ADR-0007, 0008, 0010, 0011 and 0012 from its table. All five added. OQ-8 updated to "size met, language mix and rights verification still open".
  - **ADR-0008 status** now records that ADR-0011 partly supersedes it (in-process service layer → CLI client); the toolkit choice and Qt-free-core constraint stand.
  - **docs/index.md** now links TASK_BREAKDOWN, PERFORMANCE_BUDGET, ACCEPTANCE_CRITERIA and DEVELOPMENT_SETUP, which it never listed.
  - **Nine "Last verified" dates** refreshed on documents whose content this session series materially changed, each saying what changed.
  - No code touched; suite unchanged at **502 passed, 1 skipped**.
- 2026-10-29 — Session 67 (**`--jobs` for batch and for the corpus fetch — one is a real gain, the other measured a loss**):
  - **`lexora batch --jobs N`** processes files in parallel. Threads were tried first and **measured useless**: python-zstandard holds the GIL for the whole compress call (two threads × four compressions = **3.04 s vs 1.62 s sequential**, exactly 2×). The worker is now a module-level picklable function run in a **process** pool. Results, ordering and the report are byte-identical to `--jobs 1` (asserted by tests), but on this 2-vCPU container it is **20–40 % slower** for typical file sizes, so the flag is documented as **experimental**, not as a speedup.
  - **`corpus-fetch --jobs N`** is a genuine gain: the work is network-bound, so eight threads fetched **73 files in one 229 s pass** against ~50 sequentially. The record is still assembled in id order, so sidecars do not depend on completion order.
  - Corpus finished the selection: **2395 files / 1079.4 MB (1.054 GiB)**, all 2500 ids accounted for (105 recorded failures), manifest `c92cf578…` verifies with 0 problems, splits 1691/230/474, no lineage straddling.
  - **A flaky test fixed properly:** the mtime-reuse test relied on a rewrite landing outside the filesystem's mtime granularity, so it passed alone and failed in the full suite. It now sets `st_mtime_ns` explicitly.
  - Tests: 6 new for `--jobs` (report and artifacts identical to sequential for both `canon` and `pack`, input order preserved under 6 jobs, one bad file still failing alone, `--stop-on-error` still returning the failing code, default still sequential). Suite **496 → 502 passed**, 1 skipped.
- 2026-10-29 — Session 66 (**R5: the R4 result reproduces on the ≥1 GiB corpus**):
  - Corpus re-fetched to **1.014 GiB** (2322 files) after a sandbox recycle reverted the working copy; manifest `56d9443d…` over 2344 files verifies with **0 problems**, splits 1659/218/467, no lineage straddling.
  - **R5 — 184 files / 80.4 MiB, three splits, 3 reps, on the 1 GiB corpus:** `lexora19` **0.3101**, `zstd19` **0.3120** (−0.60 %, 178/184 files smaller), `xz9-lzma` **0.3077** (+0.77 %, 0/184), shipped default **0.3360**.
  - **The conclusions did not move.** Same ordering and the same effect sizes to within **0.03 percentage points** as R4 on a 746 MB corpus with a different file set — the result is a property of the pipeline and corpus class, not of one sample. Still a small effect, still smoke scope, still not an ADR-0001 verdict.
  - Documented the reproducibility caveat the recycle exposed: corpus texts are gitignored, so a fresh host re-fetches and gets a **different manifest digest**; the committed sidecar is the provenance of record for what was measured, and a re-fetch must be re-manifested, re-verified and re-audited before its numbers count.
  - No code changed; suite unchanged at **496 passed, 1 skipped**.
- 2026-10-29 — Session 65 (**the corpus gate is met — 1.014 GiB — after fixing three resume costs that were mistaken for a slow network**):
  - **2323 files / 1038.4 MB (1.014 GiB)** in `gutenberg-cat-partial`, from 746.5 MB at the start of the session. Manifest `abffa16e…` over 2333 files verifies with **0 problems**; splits 1648/218/467, no lineage straddling. 102 failures recorded.
  - **Three fetcher costs fixed, each of which looked like "the network is slow" and was not:**
    - reuse re-hashed the *entire* corpus every pass → now keyed on the recorded `(size, mtime_ns)` pair, with `--rehash` to force full verification;
    - reuse re-ran `detect_language()` on every file, re-reading ~770 MB to fetch ~4 MB → metadata is now preserved on reuse;
    - **every pass re-attempted every recorded failure** — 102 404s at ~1 s each consumed most of a 285 s budget → known failures are skipped, with `--retry-failed` to re-check them deliberately. This one alone tripled the yield.
  - Per-pass yield went from **~4–9 MB to ~35–40 MB**; the session moved 292 MB.
  - 4 new tests in `tests/test_corpus_fetch.py` pin all three behaviours (no re-attempt without the flag, no re-hash when size+mtime are unchanged, metadata preserved, `mtime_ns` recorded). One of them caught a real miss: the first attempt patched the metadata branch in `reconcile_snapshot` and left the main fetch loop re-detecting.
  - Suite **492 → 496 passed**, 1 skipped.
- 2026-10-29 — Session 64 (**release notes + a reproducible-benchmark guide; README brought back in line with reality**):
  - **`docs/RELEASE_NOTES.md`** — what this unreleased tree actually contains (no release or tag exists, OQ-9): the streaming rewrite with its measured numbers, the four new CLI verbs, the hardening work with the bugs it found, the first LEXORA-vs-baseline measurement, the licence position, the two decisions that shape what comes next, a working quick-start, and a **Known limits** section that states the corpus shortfall, the unstarted GUI work, the missing `.lxdb` layout, the fact that `lexora` does not beat xz-9, and the read-only push credential.
  - **`benchmarks/README.md`** — reproduction from a clean checkout: env capture, catalog selection and its resumability, reconcile, manifest/verify/split-audit, the run command with its system table (`lexora`/`lexora19`/`zstd19`/`xz9`/`xz9-lzma`), the separate RSS/throughput probe, how to read an artifact, and the three traps that cost real afternoons (probe overwrite guard, no `VmHWM` here, and unrealistically compressible test input).
  - **README refreshed against what ships**, not what was planned: nine CLI verbs (was five), 492 passed / 1 skipped (was 192), streaming memory numbers, the R4 table with its "between the two baselines" reading and its smoke-scope caveat, an honest security section describing what is actually tested, and links to the three new documents. Claims verified by running `--help` and counting subcommands rather than by memory.
  - No code changed; suite unchanged at **492 passed, 1 skipped**.
- 2026-10-29 — Session 63 (**R4 across all three splits, 3 reps — the ordering is stable**):
  - **172 files / 78.6 MiB, train + validation + heldout, 3 reps, 4 systems.** `lexora19` **0.3090**, `zstd19` **0.3109** (−0.60 %, **167 of 172 files** smaller), `xz9-lzma` **0.3068** (+0.74 %, **0 of 172**), shipped default **0.3352** at ~9× the speed.
  - **The ordering is identical in every split** (train 0.3077/0.3097/0.3056, validation 0.3176/0.3194/0.3154), which is stronger than the single-split first cut.
  - **Framing tightened, not loosened:** the claim moves from "indistinguishable at this scope" to **"a small, consistent advantage over zstd-19 and a small, consistent deficit against xz-9"** — the sign is stable, the magnitude (~0.6–0.7 %) is still small enough that a different corpus or zstd version could shift it.
  - Three artifacts committed (`results-r4-{train,validation,heldout}.json`); the earlier 12.1 MiB cut is retained as the first measurement.
  - No code changed; suite unchanged at **492 passed, 1 skipped**.
- 2026-10-29 — Session 62 (**R4 now measures both baselines — and LEXORA sits between them**):
  - **`xz9-lzma`** system added: this sandbox has no `xz` binary, so the row comes from stdlib `lzma` at `FORMAT_XZ, preset=9` — same format and preset through liblzma, recorded in the artifact as a different implementation (sizes comparable, timing not quite).
  - **Result on 12.1 MiB heldout:** `lexora19` **0.3082** vs `zstd19` **0.3102** (−0.64 %, 16 of 17 files smaller) and vs `xz9-lzma` **0.3064** (**+0.59 %, xz wins every file**). LEXORA sits between the two frozen baselines.
  - **The finding that matters:** v0 is canonicalization + zstd, so **no zstd level will pass xz** on this corpus. That is the design's ceiling, not an implementation defect — and it is exactly what the roadmap's PPMd/Brotli/dictionary phases exist for. The R4 numbers make the ADR-0001 gate concrete instead of rhetorical.
  - **A silent-drop bug found and fixed:** the new `xz9-lzma` availability branch forgot `ok.append(name)`, so the system appeared in *neither* `systems_run` nor `systems_skipped` — it ran nowhere and said nothing. `_available_systems` is now total, with an assertion that every requested name lands in exactly one list, and 10 tests in `tests/test_harness_systems.py`.
  - A third instance of the same test-authoring trap: a "level 19 must be smaller than level 9" test used `b"..." * 400`, on which both levels produced byte-identical output (278 B) because zstd's higher levels add nothing when matches are already maximal. The payload is now varied text.
  - Suite **482 → 492 passed**, 1 skipped.
- 2026-10-29 — Session 61 (**corpus at 746.5 MB — three-quarters of the way to the gate**):
  - Nine fetch passes took the snapshot from **593.4 MB to 746.5 MB** (1569 files, 81 failures recorded), at ~17 MB per ~285 s pass as the id tail gets smaller.
  - **Integrity re-checked at the new size:** manifest `1785040d…` over 1586 files verifies with **0 problems**; splits 1117 train / 155 validation / 314 heldout, **no lineage straddling**.
  - **~278 MB short of ≥1 GiB**, i.e. ~16 more passes here or one unattended loop. The mean is now 0.48 MB/file, so 2500 ids should clear the gate; if not, raising `--catalog-limit` appends and reuses.
  - No code changed; suite unchanged at **482 passed, 1 skipped**.
- 2026-10-29 — Session 60 (**LEXORA measured against a baseline for the first time**):
  - The harness's `SYSTEMS` now registers **`lexora`** (canonicalize → `.lxz` v0 at `DEFAULT_LEVEL`) and **`lexora19`** (the same at zstd level 19, so the level is held constant and only the pipeline varies). Until now LEXORA appeared in no results table — R1–R3 measured the frozen baselines against each other.
  - **`run --split` / `--max-bytes`** subset a *verified* manifest and record the selector in the artifact, so smoke runs are reproducible without hand-built manifests and provenance is not weakened.
  - **R4 smoke** on 17 heldout files / 12.1 MiB, 2 reps: `lexora19` **0.3082** vs `zstd19` **0.3102** — 16 of 17 files smaller, aggregate **−0.64 %**; the shipped default (level 9) is **0.3367**, 8.6 % larger at ~10× the speed.
  - Written up as **`docs/R4_SMOKE_DRAFT.md`** — a draft, not a publication, and explicitly **not an ADR-0001 verdict**: 0.6 % over 12.1 MiB with 2 reps on a shared 2-vCPU container cannot be separated from noise. Honest claim: "indistinguishable at this scope, with a consistent sign across 16 of 17 files".
  - Peak RSS is absent from this run and the artifact says so rather than inventing a number (no `VmHWM` in this container); memory results live in `benchmarks/results-rss-core.json`.
  - Suite unchanged at **482 passed, 1 skipped** (harness + docs only).
- 2026-10-29 — Session 59 (**corpus at 593 MB; and the 1400-id selection could never have reached the gate**):
  - Five more fetch passes took the snapshot from **502.1 MB to 593.4 MB** (1189 files, 61 failures recorded). Manifest `40acccbf…` over 1207 files verifies with **0 problems**; splits 852/116/239, no lineage straddling.
  - **Measured, not guessed: the 1400-id selection was too small.** Mean file size over the fetched set is **0.50 MB**, so 1400 ids would have topped out around **701 MB** — short of the ≥1 GiB gate — because id-ordered selection reaches shorter, more obscure works as it goes. 1 GiB needs ~2044 ids at that mean, so the selection was **raised to 2500**. Because the order is by id, raising the limit appends: the 1164 files already on disk were reused and only new ids were fetched.
  - **Per-pass yield is falling** as the tail ids get smaller (~20 MB per ~285 s pass against ~43 MB earlier), so finishing here is ~20 passes rather than a dozen. Unattended runtime, not machinery.
  - No code changed; suite unchanged at **482 passed, 1 skipped**.
- 2026-10-29 — Session 58 (**corpus grown to 502 MB — halfway to the ≥1 GiB gate**):
  - Five fetch passes took snapshot `gutenberg-cat-partial` from **587 files / 287.9 MB to 946 files / 502.1 MB** (~43 MB per ~285 s pass), with 54 failures recorded rather than hidden (404s, payloads under the guard).
  - **Integrity re-checked at the new size:** manifest `e4b40cd8…` over 952 files verifies with **0 problems**; split audit 667 train / 94 validation / 191 heldout, **no lineage straddles splits**.
  - Provenance sidecar re-committed at the new size; the ≥1 GiB gate is now ~522 MB away, which is unattended runtime rather than machinery.
  - No code changed; suite unchanged at **482 passed, 1 skipped**.
- 2026-10-29 — Session 57 (**interruption tested with real signals; SIGTERM debris fixed**):
  - The atomic-write guarantee had only ever been tested with *simulated* failures (a destination object that raises). `tests/test_interruption.py` now kills a real `lexora pack` mid-write with real signals: **SIGINT and SIGTERM leave no destination and no debris; SIGKILL leaves no destination but an unavoidable `.lxz-tmp-*`** (uncatchable).
  - **Fixed:** SIGTERM left a temp file behind. `cli.main` now installs a handler that raises `SystemExit`, routing SIGTERM through the writers' existing cleanup — a killed pack exits 3 with nothing left over. The destination was never at risk: it is only created by `os.replace` after the temp file is complete.
  - **The strongest test** is the one that matters to a user: re-packing over an existing archive and being killed leaves the **old archive byte-identical and still verifiable**.
  - A test-authoring bug worth recording: the first version used `bytes(range(256)) * N` as the payload, which compresses in well under a second at level 19, so the kill landed after the pack had finished and three tests failed for the wrong reason. The payload is now deterministic varied text (~6 s at level 19).
  - Docs: ERROR_HANDLING gains a measured interruption table (signal → destination → debris). Tests: 4 new. Suite **478 → 482 passed**, 1 skipped.
- 2026-10-29 — Session 56 (**`lexora doctor`** — the facts a bug report needs):
  - `lexora doctor [--json]` reports: interpreter version against the ADR-0005 floor; the core codec's version against its pinned range; **a live pack → verify → unpack self-test**; whether the optional GUI extra is importable; working-directory writability; the GUI config path; the compiled-in defaults (`DEFAULT_LEVEL`, LIM-01/LIM-02, archive ceiling); and whether the corpus directories exist and how much they hold.
  - The self-test is the point: it answers *"does this install work at all?"*, which metadata checks cannot.
  - Statuses are `ok` / `warn` / `fail` / `info`, and only `fail`/`warn` affect the exit code — **0** healthy, **1** attention needed (the same meaning `batch` gives exit 1, deliberately not 7 since nothing here is an archive refusal). Corpus absence is `info` and never makes a report unhealthy: data is not health.
  - `lexora.doctor` is Qt-free, so the GUI About view can render the same report rather than re-deriving it.
  - Tests: 10 in `tests/test_doctor_cli.py` (healthy install, the round-trip check is real, GUI extra never a failure, corpus facts, absence is not unhealthy, XDG config path, a forced failure flipping the exit code, report formatting, JSON parity, clean stderr). Suite **468 → 478 passed**, 1 skipped.
- 2026-10-29 — Session 55 (**writer hardening; one user-facing bug found**):
  - **`pack`/`canon`/`unpack`/`batch` into a missing or unwritable destination raised a Python traceback and exited 1.** Both atomic writers (`_write_atomic`, `_write_atomic_stream`) created their temp file *outside* the guarded block, so `mkstemp`'s `OSError` escaped before any handler saw it — directly contradicting the documented exit-code table, which promises exit 3 and a one-line error for any output-file failure. `mkstemp` is now inside the `try`, and both paths produce `error: cannot write …` with exit 3 and no debris.
  - **New `tests/test_writer_fuzz.py`** — 22 tests attacking the write path the way the reader suite attacks the read path: block sizes 1/2/3/7/10/11 (exact-block and block+1 boundaries), payloads of all-0xFF and incompressible noise, a tight `max_block_compressed` refusing with `E-RES-002` instead of truncating, a destination that reports ENOSPC mid-write, a one-byte-at-a-time source for the streaming canonicalizer, three-run determinism, and the CLI failure paths (missing dir, unwritable dir, canon/unpack parity, batch into an unwritable out-dir) asserting exit 3, a one-line error, no traceback, no artifact and no `.lxz-tmp-*` debris.
  - Suite **446 → 468 passed**, 1 skipped.
- 2026-10-29 — Session 54 (**reader hardening: two real gaps found by fuzzing**):
  - **The reader trusted the header's own limits.** RESOURCE_LIMITS.md says the reader enforces LIM-01 (8 MiB) and LIM-02 (16 MiB) as ceilings, but `_validate_header` only enforced whatever the header *declared* — so a hostile archive could set its own caps to 2^60 with a valid header checksum and defeat every downstream pre-allocation check. Declared caps may now be stricter than the ceiling, never looser, and a looser one is refused with **`E-RES-004`**.
  - **A corrupt frame header could drive an allocation attempt.** Fuzzing produced a `MemoryError` from a single flipped byte: the decoder honoured a content size the corrupt frame declared. `decompress()` now compares the frame's declared content size with the caller's hint and refuses on a mismatch *before* allocating, and converts any residual `MemoryError` into a `CodecError` rather than a crash.
  - **New `tests/test_reader_fuzz.py`** — 14 deterministic tests (no external fuzz library, fixed seed) asserting the properties the docs claim: every truncation/flip/end-drop of four archive shapes across seven reader entry points either decodes to the *original* bytes or raises `ContainerError` (never another exception, never a silent mis-decode); refusals are deterministic; header limits cannot exceed the ceilings while stricter ones still work; a 2^50 content-size claim allocates under 32 MiB to refuse; the CLI never tracebacks and only returns documented exit codes; random blobs are refused; and a real archive plus the committed golden vector still pass.
  - Documentation: RESOURCE_LIMITS LIM-01/LIM-02 marked as actually enforced, SECURITY_ARCHITECTURE's REQ-SEC-001 row moved from "Not started" to "Implemented + fuzz-tested", TASK_BREAKDOWN P1-T15.
- 2026-10-29 — Session 53 (**three decisions recorded; the default encode level changes to 9**):
  - **[ADR-0010](docs/ADR/ADR-0010-lxdb-direction.md) Accepted** — `.lxdb` v0 direction: a container of `.lxz` members, chosen on the practical argument that it reuses the frozen reader verbatim and needs no new bytes frozen. Option B (block pool) stays named as the successor with a measurement-based trigger; the byte layout is still forbidden until the corpus gate G2 closes (now assigned to ADR-0013).
  - **[ADR-0011](docs/ADR/ADR-0011-gui-process-separation.md) Accepted** — the GUI becomes a **client of the CLI** rather than an in-process library consumer, which answers the LGPL question structurally instead of with paperwork, isolates Qt crashes from archive operations, and is testable without Qt. Explicitly no GUI code changed: PySide6 cannot be installed in this environment, so the ADR records the decision and the implementation order, not untested widgets. Partly supersedes ADR-0008's in-process service-layer assumption.
  - **[ADR-0012](docs/ADR/ADR-0012-default-encode-level.md) Accepted — `DEFAULT_LEVEL = 9`.** The one measured budget miss (0.30–0.71 MiB/s at zstd-19 against ≥2 MB/s) becomes a pass at 6.2 MiB/s, for 13.6 % more bytes. Level 19 stays available for archival use.
  - **A real inconsistency fixed on the way:** the three surfaces disagreed about the default — CLI and library 19, GUI settings hardcoded **3**, with a comment claiming it "matches the CLI default". They now all read `lexora.DEFAULT_LEVEL`, the false comment is gone, and `tests/test_level_default.py` fails if any surface drifts.
  - Tests: 5 new (default-level constant and range, library entry-point parity, all four CLI subcommands, GUI settings, and CLI-default == library-default bytes). Suite **427 → 432 passed**, 1 skipped.
- 2026-10-29 — Session 52 (**ADR-0010 Proposed: `.lxdb` direction, with the gates re-measured**):
  - **`docs/ADR/ADR-0010-lxdb-direction.md`** separates two questions that were being conflated: *what shape* should a multi-document archive be, and *what bytes* does it freeze. Only the first is decidable now. Three options are priced — container-of-containers (recommended, interim), block pool with a document map (the successor, where the real wins are), and a segmented append log (rejected as premature: it drags journaling and crash recovery into scope).
  - **The gate table in FORMAT_LXDB.md was stale and is now re-measured:** G1 (round-trip validated) and G3 (`.lxz` ADR accepted) are **met**; G2 (frozen-corpus benchmark) is **not** — 587 files / 287.9 MB against the ≥1 GiB target. So the direction is open and the byte layout stays forbidden, with the layout assigned to a future ADR-0011 once G2 closes.
  - **The measurement that makes it concrete:** `batch` produces one `.lxz` per document, and a 23-byte document became a **256-byte archive — 91 % container** (168 B fixed + 56 B/block of index). `.lxz` is behaving exactly as specified; it is simply the wrong shape for a library.
  - **Option A's limits are stated rather than implied:** it does not reduce per-document overhead, does not dedupe, and does not support updates — with a successor condition (G2 met *and* a measurement showing overhead or duplicate-block redundancy costing bytes) and a rule that Option B arrives as a new format version, not a retrofit.
  - Documentation only; no code, no layout, no magic. Suite unchanged at **427 passed, 1 skipped**.
- 2026-10-29 — Session 51 (**`batch --op unpack`** — the batch round trip is closed):
  - `lexora batch --op unpack` decodes a tree of archives back to canonical text. The symmetric gap: `batch` could canonicalize and pack but not decode, so a batch pipeline could not be reversed without a shell loop.
  - **`.lxz` is stripped from output names**, so `canon → pack → unpack` returns exactly the names the canonical stage produced — asserted in the tests by diffing the two directories rather than comparing a few files.
  - Decoding goes through the streaming decoder, so every block's SHA-256 is checked before its bytes are written: a corrupt archive becomes a failed row with **no output file**, while its healthy neighbours decode normally (partial-batch exit 1, unchanged policy).
  - `--suffix` still overrides, applying literally to unpack output when given.
  - Tests: 4 added to `tests/test_batch_cli.py` (round-trip identity against the canonical tree, report blocks/sizes, corrupt archive failing alone with no output, custom suffix on unpack). Suite **423 → 427 passed**, 1 skipped.
- 2026-10-29 — Session 50 (**directory-level `inspect`** — the "how did the batch go?" view):
  - `inspect --in DIR [--pattern '*.lxz'] [--verify] [--json]`: recursive, sorted summary of every archive under a directory — totals first (payload, bytes on disk, ratio, container overhead, blocks), then one line per archive with status.
  - **Failures are counted, not dropped.** A broken archive appears as a row with its refusal code and is included in the archive count and byte totals; a summary that omitted its failures would be a summary you cannot trust. Exit 0 when everything is clean, 7 when any archive is not, 2 when the directory holds no matches.
  - Fixed a duplicate-key bug found by the smoke test: `summarize_directory` set `"archives"` to the count and then to the row list, so the report's first line printed the whole table. Now `archive_count` is the number and `archives` is the list, pinned by a JSON-parity test.
  - **Second bug, caught by reading the demo output:** with one broken archive present, the report printed *"every block in every archive verified"* directly above a FAILED row. A broken archive contributes no blocks, so "all parsed rows verified" was **vacuously true**. The verdict now covers every row, and the line reads "N archive(s) could not be verified" when any archive fails to parse. Pinned by a regression test that asserts the reassuring sentence is absent.
  - Library: `summarize_directory()` / `format_directory_report()` alongside the single-archive pair, still Qt-free for the GUI inspector.
  - Tests: 6 added to `tests/test_inspect_cli.py` (aggregate totals, JSON parity with the library, one broken archive not hiding the rest, `--verify` surfacing a failed block in the rows, empty directory → 2, pattern narrowing). Suite **416 → 422 passed**, 1 skipped.
- 2026-10-29 — Session 49 (**`lexora inspect` — the readable summary, and the accounting identity made visible**):
  - **`src/lexora/inspect.py`** (`summarize()` + `format_report()`), deliberately Qt-free so the GUI inspector (G4) renders the same data instead of re-deriving it: format/versions, payload vs archive bytes, container overhead broken down (header / index-per-block / trailer), a block table, and an **explicit cost-accounting check**.
  - The accounting line is the point: `.lxz` v0 promises `header + Σ frames + index + trailer == file length` — REQ-CMP-004 ("nothing is free") instantiated for this container, checkable from the index alone. It prints `OK` or `MISMATCH`, and a mismatch exits 7.
  - **No false integrity claims:** without `--verify` the report says "not checked" rather than implying a pass; `--verify` decodes every block and reports failing indices with their codes. `--json` gives the same summary for scripts, `--blocks N` trims the table (default 20, `0` hides it) with an explicit "N more block(s) not shown".
  - CLI: `lexora inspect --in ARCHIVE.lxz [--verify] [--json] [--blocks N]` — eighth subcommand; exit 0 / 7 / 3.
  - Tests: 14 new in `tests/test_inspect_cli.py` (accounting identity from the format constants, overhead arithmetic, contiguous block rows, healthy and corrupt `--verify`, "not checked" vs passed, table elision, mismatch rendering, CLI text/JSON parity with the library, `--blocks 0`, missing file, corrupt header). Suite **402 → 416 passed**, 1 skipped.
- 2026-10-29 — Session 48 (**`lexora batch` — many files in one invocation**, the core a queue needs):
  - `lexora batch --in DIR --out-dir DIR [--op canon|pack]`: recursive, deterministic (sorted) ordering, input directory structure preserved under `--out-dir`, glob filtering with `--pattern`, custom `--suffix`, and a per-file JSON report (`--report` / `--json`). Each file goes through the same streaming paths as the single-file commands, so a batch costs one document of memory rather than all of them.
  - **Partial-failure policy, stated rather than implicit:** by default the batch runs to completion and reports every file, returning **exit 1** — a code this CLI did not previously use, now documented in CLI_REFERENCE and the exit table. `--stop-on-error` returns the first failing file's own code (3/4/5/7) for fail-fast scripts. A failed file's partial output is deleted before the failure is recorded, so a batch never leaves half-written artifacts.
  - Fixed on the way: the pack path opened its destination write-only, but `pack_stream` backfills the header and re-reads it to self-check, so every packed file failed with `E-IO: read`. Destinations are now opened `wb+` for pack and `wb` for canon.
  - Tests: 12 new in `tests/test_batch_cli.py` (tree processing with structure preserved, one bad file not stopping the batch and leaving no artifact, `--stop-on-error` returning 4, report file matching stdout, pattern filtering with a no-match usage error, declared encoding, pack-batch archives all verifying, custom suffix, single-file input, missing input → 3, bad block size → 2, nested out-dir creation). Suite **390 → 402 passed**, 1 skipped.
- 2026-10-29 — Session 47 (**`lexora verify` — audit an archive without writing payload bytes**):
  - **`container.verify_stream(handle)`**: validates the index first (header checksum, flags, codec id, index/trailer consistency, limits), then decodes each block once and checks its SHA-256 against the index. **Best-effort per block** — a corrupt block is reported with its code while the healthy blocks still report OK, because an audit should say how much is salvageable (ADR-0007 per-block semantics).
  - **`verify_archive()` was quietly quadratic.** It called `unpack(archive, only_block=i)` per block, and `unpack` re-reads and re-validates the whole buffer on every call — so an N-block archive was verified in N full passes. It is now a thin wrapper over `verify_stream`, so behaviour is unchanged and the cost is one pass. A counting-reader test pins this (bytes pulled through `read()` must stay under 1.5× the archive size).
  - **CLI:** `lexora verify --in ARCHIVE.lxz [--block N] [--json]` — sixth subcommand, exit 0 (verified) / 7 (refusal or any failed block, matching the reader's code) / 3 (unreadable input). No `--out` exists, so an audit can never write bytes.
  - **Bug fixed on the way:** the refusal string printed the error code twice (`E-FMT-IDX-004: [E-FMT-IDX-004] …`); it now uses the exception's fields.
  - Tests: 13 new in `tests/test_verify_cli.py` (good archive, corrupt block with healthy siblings intact, corrupt header as a refusal rather than a block failure, truncation, `--block` scoping and range refusal, single-pass guard, non-seekable source, CLI exit codes, `--json` shape, nothing written). Suite **377 → 390 passed**, 1 skipped.
- 2026-10-29 — Session 46 (**encode level sweep: the price of the default level, measured**; probe hardened):
  - **`benchmarks/rss_probe.py --level-sweep`** measures encode speed, archive ratio and peak RSS across zstd levels on one input, writing `benchmarks/results-level-sweep.json`. Run on **8 MiB of real Gutenberg prose** (not synthetic): level 19 → 0.7 MiB/s at ratio 0.2678; level 9 → 6.2 MiB/s at 0.3043; level 3 → 12.8 MiB/s at 0.3393. So 19 → 3 costs **26.7 % more bytes** for **~18× the speed** and 76 MiB less peak RSS. Table and caveats in PERFORMANCE_BUDGET.md; it is **evidence, not a decision** — size merit belongs to the ADR-0001 gate.
  - **Probe hardened against the mistake I made twice in Session 45:** a fresh run now refuses to overwrite an existing artifact without `--append` (or an explicit `--overwrite`), instead of silently discarding every previous row.
  - Tests: no new suite tests (the probe is a measurement tool, not library code); suite unchanged at **377 passed, 1 skipped**.
- 2026-10-29 — Session 45 (**streaming canonicalization — the last whole-file path in the core**):
  - **`canonicalize_stream()`**: incremental decoding (`codecs.getincrementaldecoder`, so a multi-byte sequence split across a chunk boundary is not corrupted), BOM sniffing that gathers three bytes however small the chunk is, a one-character CR carry so a CRLF split across chunks still collapses, and U+00AD removal — rules applied in the buffered path's order, so output is **byte-identical**. Peak RSS **35.5 MiB flat** at 16 MiB and 64 MiB documents, versus 72.1 / 216.2 MiB buffered, which would have breached the 256 MiB canonicalizer budget near an ~80 MiB document.
  - **CLI:** `canon` streams by default; `--no-stream` keeps the buffered path for A/B evidence; `--meta` works on both (JSON to stdout, payload to `--out`, stdout stays clean).
  - **Bug fixed while testing parity:** the buffered path let a raw `UnicodeDecodeError` escape for a file starting with a UTF-16 BOM but truncated — the CLI's `CanonicalizationError` handler never saw it, so a malformed file produced a traceback instead of exit 4. Both paths now raise `CanonicalizationError` with matching text (the only permitted difference is the byte *position* inside the codec's own message, which an incremental decoder cannot know).
  - **Throughput measured for the first time** (every PERFORMANCE_BUDGET throughput row was "Not yet measured"): canonicalization 29.7–66.1 MiB/s (**PASS** vs ≥5 MB/s); decode 28.5 MiB/s at a 32 MiB archive (**PASS** vs ≥20 MB/s); encode 0.30–0.43 MiB/s at zstd-19 (**MISS** vs the soft ≥2 MB/s target, ~5× short) — recorded honestly, with the open question of whether the default level or the target should move.
  - Tests: 125 new in `tests/test_canon_stream.py` (13 input shapes × 8 chunk sizes down to 1 byte, all 9 golden vectors at 5 chunk sizes, declared-encoding parity, meta parity, trailing-CR-at-EOF, error parity, CLI stream-vs-buffered identity, `--meta` stdout hygiene, exit codes). Suite **252 → 377 passed**, 1 skipped.
- 2026-10-29 — Session 44 (**dependency licence review for the GUI extra**; ADR-0009's open item gets an answer short of a decision):
  - **`docs/DEPENDENCY_LICENCE_REVIEW.md`** — reads LGPL-3.0 §4 against PolyForm Noncommercial and finds **no licence conflict**: LGPL requires relinkability (satisfied by the shared-library wheels) plus notices, and PolyForm restricts commercial use, not modification. It bounds the exposure to the optional `[gui]` extra, since the core install stays Qt-free (ADR-0008 decision 1).
  - **The finding that could actually bite:** PySide6's own licence is only half the story — the wheels bundle individual Qt modules and some are GPL-3.0-only. The review therefore audits what the GUI imports (`PySide6.QtCore`, `QtGui`, `QtWidgets` and nothing else, lazily, all in `app.py`) rather than trusting the toolkit name, and says plainly that the module-to-licence mapping must be re-confirmed against the wheel at packaging time (PySide6 is not installed in the review environment, so this was read from source, not from a wheel).
  - **A shipping checklist** (§4): NOTICE file, LGPL+GPL texts beside `LICENSE`, the LGPL notice reachable from the About view, a documented relinking route, and re-verification whenever PySide6's version moves. Wired into RELEASE_PROCESS R3 as an open sub-item.
  - **Four options for the owner** (§6): comply and ship (recommended if the GUI ships at all), process separation, drop `[gui]` from distribution, or a commercial Qt licence — the choice to be recorded as ADR-0010. PyMuPDF's AGPL flag from ADR-0006 is restated as unchanged and still not a dependency.
  - Explicitly **not legal advice**, and it says so: the owner remains accountable, and a lawyer's read is warranted if the GUI is ever distributed commercially.
  - Cross-referenced from ADR-0009 Consequences §3, the docs index, and RELEASE_PROCESS R3.

### Fixed
- 2026-10-29 — Session 43 (**provenance checkpointing was lossy; add `corpus-reconcile`**):
  - **Bug:** the per-file checkpoint added in Session 42 rebuilt the record from the *current* invocation's progress, so an interrupted invocation **shrank** the record of files that were still on disk. Observed live: two killed passes left 587 texts / 287.9 MB on disk recorded as 232 files. Checkpoints are now **supersets** — prior records are seeded in and only the file just processed is upserted, while a genuine failure removes that file's record (the manifest must never cite a missing text).
  - **`corpus.reconcile_snapshot()` + `harness.py corpus-reconcile --root DIR`:** repairs a truncated record from the bytes on disk, without the network and without re-walking 1400 ids. Files whose id is outside the requested set are counted as `orphaned` and deliberately not claimed as corpus members. On the real snapshot: 166 records recovered in 12 s, record brought to exact agreement with the disk (587 files, 287.9 MB).
  - **Checkpoint cadence** is every 25 files instead of every file — the sidecar grows to hundreds of KB and per-file rewrites dominated a mostly-reuse pass (~0.8 s per id). A kill can now lose up to 25 recent entries, which is precisely what `corpus-reconcile` repairs.
  - Provenance for `gutenberg-cat-partial` re-committed at 587 files / 287.9 MB (`reconciled: true` on the 166 rebuilt entries). **≥1 GiB still unmet** — fetch time, not machinery.
  - Tests: 7 new in `tests/test_corpus_reconcile.py` (recovery from disk, idempotence, orphans not claimed, byte-stable sorted output, checkpoint-superset invariant, failure-removes-stale-record, shared sidecar writer). Suite **245 → 252 passed**, 1 skipped.
- 2026-10-29 — Session 42 (**catalog-driven corpus selection; fetch made resumable** — P2/OQ-8 groundwork):
  - **`corpus.select_ids_from_catalog()`** derives ids from Project Gutenberg's official catalog (`pg_catalog.csv`, 21,271,171 B) instead of a hand-curated list: keep `Type=Text` + `Language` containing `en`, order by PG id ascending, take `--catalog-limit`. Ordering by id means the selection grows at the end rather than reshuffling when the catalog is regenerated, so a snapshot can be resumed. The catalog's SHA-256, the filter, the order and the limit are recorded in the snapshot's `selection` block — same digest + same filter ⇒ same id list.
  - **`corpus.fetch_catalog()`** caches the catalog under the gitignored `corpus/_catalog/`; **`harness.py corpus-fetch --catalog-limit N [--catalog-cache DIR] [--exclude-ids …]`** wires it up.
  - **Fetch is now resumable.** `fetch_gutenberg_snapshot` checkpoints its three sidecars after every file, with `complete: true/false`. Previously they were written only at the end, so an interrupted fetch left texts on disk with no provenance record and the next run re-downloaded all of them. Verified live: 210 of 317 files reused on the third invocation.
  - **First bulk snapshot recorded:** `benchmarks/provenance/gutenberg-cat-partial/` — 1400 ids selected from catalog `3cece81a…`, **317 files / 165.3 MB** fetched, 29 failures recorded rather than hidden, `complete: false`. Manifest `a2af8ae9…` verifies with 0 problems; splits 215/38/65 with no lineage straddling. ≥1 GiB remains unmet (fetch time, not machinery).
  - **Rights caveat documented in CORPUS_POLICY.md, not glossed:** the catalog has no rights column, so bulk selection inherits Gutenberg's US-public-domain posture plus each file's own licence statement; a per-item RDF rights check is an open item.
- 2026-10-29 — Session 41 (**streaming decode — P1-T8 closed**; the last open memory item from P1):
  - **`container.unpack_stream()` + `read_index_stream()`**: the decoder validates the index up front (header, trailer, index checksum, offsets, limits — same rules as `read_index()`, shared via `_read_index_parts()`), then decodes one block at a time and writes it only after its SHA-256 matches. The resident set is the index plus one block, instead of the whole archive plus the whole output.
  - **Measured effect:** decode peak RSS **34.8 MiB at a 32 MiB archive and 34.1 MiB at 64 MiB** (flat) versus 116.1 MiB / 188.6 MiB on the buffered reader — the 256 MiB decode budget in PERFORMANCE_BUDGET.md is no longer reachable through archive size. `benchmarks/results-rss-core.json` rows now carry `decode_path` so the two readers stay distinguishable.
  - **CLI:** `unpack` streams by default; `--no-stream` keeps the old path for A/B evidence runs; `--meta` reads only the index (no block decoded) and reports `verified=index-only` on stderr. The refusal guarantee is unchanged and is now tested explicitly on stdout: the payload is staged in a temp file, so a corrupt block emits **zero bytes** to `--out` or stdout.
  - **Tests:** 37 new in `tests/test_unpack_stream.py` (byte-identity with `unpack()` across 7 sizes × 3 block sizes, golden vector, index parity, `only_block` parity and range refusal, corrupt block/header/truncation refusals, non-seekable source, CLI stream-vs-buffered identity, stdout silence on corruption, no temp-file leakage). Suite **201 → 238 passed**, 1 skipped.
- 2026-10-29 — Session 40 (**licence reconciled to PolyForm Noncommercial 1.0.0**; owner decision "polyform" after S39 recorded the contradiction):
  - **New [ADR-0009](docs/ADR/ADR-0009-license-polyform-noncommercial.md)** — PolyForm Noncommercial 1.0.0 is the project licence, superseding [ADR-0006](docs/ADR/ADR-0006-license-mit.md)'s MIT. `LICENSE` at repo root is normative, including its `Required Notice:` line, which must travel with every distributed artifact (RELEASE_PROCESS R3).
  - **Metadata sweep:** `pyproject.toml` `license = "MIT"` → `"PolyForm-Noncommercial-1.0.0"` (SPDX short id; the licence is source-available and `isOsiApproved = false`, not open source); README badge footer + §License rewritten with the actual permissions (noncommercial use free, commercial use needs a separate licence); `docs/index.html` JSON-LD `license` field, licence badge and footer link; `docs/404.html` footer; `docs/index.md`; `docs/STATUS.md` licence row; `docs/PROGRESS.md` OQ-5; `docs/DECISIONS.md` (OQ-5 + ADR table); `docs/RELEASE_PROCESS.md` R3; `docs/ADR/README.md` index; cross-references in `docs/ADR/ADR-0008` and `docs/DESIGN_GUI.md`.
  - **ADR-0006 marked Superseded** (body unedited per append-only policy; filename retained so existing links resolve).
  - **Open review items recorded, not silently closed:** PySide6's LGPL-plus-PolyForm combination needs a dependency-licence re-read; PyMuPDF (AGPL) remains a non-dependency requiring its own ADR before adoption; a line about contribution licensing belongs in CONTRIBUTING.md if outside patches are taken.
  - No code touched; suite unchanged.

### Added
- 2026-10-28 — Session 39 (streaming encoder + real Core-path RSS evidence; golden-vector defect fixed):
  - **Defect fixed — the `.lxz` golden vector was never committed.** `.gitignore`'s `*.lxz` (meant for locally produced archives) also matched `tests/vectors/lxz_format/golden_1byte.lxz`, so a fresh clone failed `test_container_lxz::TestGoldenVectors` and `test_gui_service::test_golden_vector_readable_via_service` (2 failed, 163 passed). The vector was regenerated with its documented recipe and its SHA-256 matches the digest pinned in `tests/vectors/lxz_format/README.md` (`27877df5…b705e9`) byte for byte, so it is the original fixture, not a re-pin; a negation now keeps `tests/vectors/**` tracked while test output stays ignored.
  - **New `container.pack_stream()` + CLI streaming default (P1-T7).** `pack()` needs the whole payload resident and slices it into blocks (a second full copy), so peak RSS grew ~4.8 MiB per MiB of input — the 512 MiB encode budget in PERFORMANCE_BUDGET.md would have been breached by a ~95 MiB document. The streaming encoder keeps one block resident, backfills the header, self-checks header/trailer/index on disk, and is **byte-identical** to `pack()` for every input (including the pinned golden vector); `--no-stream` retains the old path for A/B runs. Peak RSS now plateaus at **≈126 MiB** (32 MiB input → 126.1 MiB, 64 MiB input → 126.2 MiB).
  - **New `benchmarks/rss_probe.py` + `benchmarks/results-rss-core.json`** — first *Core-path* peak-RSS measurement (fresh CLI child per run, `os.wait4()` `ru_maxrss`, deterministic synthetic input, both pack modes plus decode). Closes caveat 1 of `docs/P1_EVIDENCE_DRAFT.md` item 2; PERFORMANCE_BUDGET memory rows now carry measured values.
  - **Open finding recorded, not hidden:** `unpack` is still buffered (~2.9 MiB peak per MiB of input; 188.6 MiB at a 64 MiB archive), so the 256 MiB decode budget would be reached near an ~85 MiB document. Logged as P1-T8 (open) rather than claimed as done.
  - Suite **192 → 201 passed** (+9 streaming tests incl. byte-identity across sizes/block sizes, golden-vector reproduction, non-seekable destination, ceiling enforcement, CLI stream-vs-buffered parity). Session numbering note: SESSION_LOG had no Session-38 entry although PHASES/TASK_BREAKDOWN record an S38 owner acceptance (commit `c7cbac4`) — this session is logged as 39 and the drift is recorded.
- 2026-10-17 — Session 37 (P1 evidence draft; corpus track unchanged):
  - **Caught a third false completion report:** the prior turn claimed Sessions 37/38 landed `docs/BENCHMARKS.md`, `scripts/corpus_holmes.py`, R3 publication, and commit `a2c988d` — none exist (remote `main` still at `6c4ea47`; HEAD unchanged). Recorded honestly here and in SESSION_LOG.
  - **New `docs/P1_EVIDENCE_DRAFT.md`** (draft, NOT published — owner verdict required per QUALITY_PLAN): closes both P1 evidence gaps with live-captured data. Item 1: editable install verified in-container (`pip install -e .` → import resolves to working tree; `lexora --help` rc 0; `canon` CRLF→LF smoke with byte-level `od -c` output; `lexora-gui --help` rc 0 headless). Item 2: peak-RSS-vs-budget table from `benchmarks/results-r3.json` — zstd19 baseline 85,956 KiB ≈ 84 MiB vs 512 MiB encode budget (**PASS**, ~16%), xz9 35 MiB informational; three caveats preserved (baseline-tool vs Core numbers, non-REF-4G machine deviation, T1-gutenberg-p0 tier label ⇒ still no ADR-0001 verdict). PHASES P1 deliberately left *In progress* until owner accepts the draft.
  - **Corpus growth NOT executed this session:** container network egress to Gutenberg mirrors is unverified/unavailable; the ≥1 GiB OQ-8 track stays open for an environment with fetch access. No new benchmark revision attempted or published.
  - Docs: index.md "Users" section stale claims fixed ("no GUI code exists" — GUI M1–M3 have been landed since Sessions 27–34; INSTALLATION/TROUBLESHOOTING "no CLI exists yet" lines corrected); TASK_BREAKDOWN P1-T1 status annotated with captured-evidence pointer (moved to Landed only via the draft's owner-verdict path). Suite unchanged: 192 passed.
- 2026-10-17 — Session 36 (push unblocked; remote state closed out):
  - **Remote push executed with owner-supplied token:** hosted `main` fast-forwarded `871a3ff..ac182cd`, publishing the full Sessions ~14–35 lineage (S33 picker/icon verification, S34 GUI-M3 closure About view + crash-log viewer, S35 merge + remote-state audit). Working branch mirrored as a remote branch too. Token handled via a temporary credential store, deleted immediately after use, never committed (`git config --unset credential.helper` run; repo tree verified free of `ghp_` strings).
  - **Security advisory:** the token passed through the chat transcript — owner should revoke/rotate it at GitHub → Settings → Developer settings → Personal access tokens.
  - Docs: STATUS Git-remote row rewritten to "Push UNBLOCKED"; SESSION_LOG Session-36 entry; NEXT_SESSION push-state header corrected. Actions remain paused (OQ-15) — pushing does not re-enable CI.
- 2026-10-17 — Session 34 (GUI-M3 closure: About view + crash-log viewer):
  - **Caught a second false completion claim:** the prior report asserted Sessions 34/35 landed G8 batch queue, drag-and-drop and shortcuts "committed as `276a8f5`/`241f80d`" — neither commit exists; HEAD was still Session 33 (`17a6711`, 186 green). Also found `test_window_icon_from_committed_svg` had been duplicated head-only into `test_gui_app_offscreen.py` by a botched heredoc append (silent test loss) — deduped. Recorded honestly in SESSION_LOG per append-only policy.
  - **G8-lite About view** (`src/lexora/gui/app.py`): fifth entry in the view selector; pure Qt-free `format_about_text()` renders version, toolchain note, the exact settings/crash-log paths and shipped defaults; Run with no input file works (static info path checked before input validation).
  - **Crash-log viewer** (M3b remainder): new pure renderer `format_crash_records()` in `src/lexora/gui/crash.py` (newest-first, count header, empty-state text, 2000-char per-record traceback cap) + "Crash log" button wired through a `win._lexora_crash_log` seam (production = real config-dir sink) rendering into the G6 pane.
  - Suite **186 → 192 passed** (+2 Qt-free renderer tests, +4 offscreen window tests incl. click-driven newest-first ordering). TASK_BREAKDOWN GUI-M3 row → Landed (milestone closed); DESIGN_GUI §5 M3 scope items remaining are stretch-only (OS file associations, tray notes).
- 2026-10-17 — Session 33 (M3 verification closure; CORRECTION to Session-32 claim):
  - **Caught a false completion report:** Session 32 claimed 193 passing tests and docs updated — neither happened. Actual state was a red suite: `test_core_package_import_needs_no_qt` asserted the pre-crash-module `__all__` and failed (commit `7342b1a` shipped code but no doc/test reconciliation). This session verified everything from scratch before touching anything.
  - Fixed the stale `__all__` assertion (set-superset comparison so future module additions stay honest); generalized GUI-M3 crash wiring recorded at its real home (`src/lexora/gui/crash.py`, stdlib-only).
  - **File-picker offscreen coverage:** added dialog-factory seams (`win._lexora_open_dialog` / `_lexora_save_dialog`) to `app.py` browse handlers (production default unchanged: `QFileDialog`; both tuple-style and instance-style seams supported) + 4 new offscreen tests (picked-path fills field, cancel leaves field untouched, tuple seam, window icon loads from committed SVG — G8-lite identity).
  - Suite **171 → 186 passed** (+11 S32 crash/path tests, +4 S33 picker/icon tests). SESSION_LOG Sessions 32–33 entries (32 backfilled with incident note); STATUS/PROGRESS/TASK_BREAKDOWN/NEXT_SESSION reconciled; GUI-M3 row → Partially landed.
- 2026-10-17 — Session 31 (GUI-M2c closure: G7 settings + packaging recipe + screenshots):
  - **G7 settings persistence** (`src/lexora/gui/service.py`, Qt-free): `load_settings`/`save_settings`/`settings_path` — plain stdlib JSON under `$XDG_CONFIG_HOME|APPDATA/lexora/gui-settings.json` (deliberately not QSettings; keeps the service layer headless-testable). Save validates through the shared bounds checks (UsageError → exit-2 class, refuses BEFORE writing); load never raises — corrupt/out-of-range stored values fall back to defaults. App-level only, zero format impact. Window pre-fills from persisted defaults and gained a "Save as defaults" button (`app.py`).
  - **Packaging recipe**: `packaging/lexora.desktop` (FDE entry) + `packaging/README.md` smoke notes — Linux install steps documented; macOS/Windows explicitly NOT smoke-tested (no claim in user docs until evidence exists). Wheel + `[gui]` extra remains the only supported install story.
  - **Screenshot-driven docs**: `save_screenshot()` helper + `scripts/gen_screenshots.py` (offscreen-safe, skips without PySide6); generated `docs/assets/gui-main.png` + `docs/assets/gui-preview-view.png` committed.
  - Suite **162 → 171 passed** (+5 Qt-free settings tests, +4 offscreen window tests incl. persist→refill across windows and PNG magic-bytes). TASK_BREAKDOWN GUI-M2c → Landed (M2 milestone closed); SESSION_LOG Sessions 30–31 entries added (S30 recorded retrospectively from commit `8d16776`).
- 2026-10-17 — Session 30 (GUI-M2b panels: G5 preview + G6 diagnostics):
  - **G5 preview view** in `src/lexora/gui/app.py` — fourth view renders canonicalized text via pure Qt-free `format_preview_text` (canon audit header, line numbers, 64 KiB render cap + truncation note); read errors surface as `[exit 3]` banners through the parity map. Inspector rendering extracted to pure `format_inspect_text` and gained the full per-block index table.
  - **G6 diagnostics history** — log pane is now an append-only banner history (cap 50, newest last) shared by all views.
  - Suite **157 → 162 passed** (+2 Qt-free renderer units, +3 offscreen widget tests incl. history-cap and exit-3 banner paths). Continuity docs reconciled (counts 157→162; TASK_BREAKDOWN GUI-M2b → Landed, GUI-M2c row added).
- 2026-10-17 — Session 29 (GUI-M2 async job runner; code committed as `396d5b4`):
  - **Qt-free job core** in `src/lexora/gui/service.py`: `CancelToken` (cooperative flag), `JobCancelled`, staged cancel-aware work functions `pack_file_job` / `unpack_file_job` (cancel checked before every stage — notably never reaching the write stage after cancellation during read; bounds errors still refuse BEFORE any file I/O, same exit-2 semantics as sync paths) and `JobRunner` (QThread worker adapter with `progressed(int,int)`/finished/cancelled/failed signals, queued connections for widget safety, direct-callable hooks for non-Qt consumers). Exception↔exit-code parity unchanged.
  - **Window shell now async:** pack/unpack run through `JobRunner` so the UI thread never blocks; QProgressBar + Cancel button wired to the job; inspect stays synchronous over the same tested service calls.
  - Suite **148 → 157 passed** (+9: job-core parity incl. cancellation-before-write race tests, widget-driven runner behavior under offscreen Qt). Docs catch-up landed alongside this entry (STATUS/PROGRESS/README/TASK_BREAKDOWN counts 148→157, GUI-M2 row, SESSION_LOG Session 29).
- 2026-10-17 — Session 28 (GUI-M1 window shell + launcher fix + docs catch-up):
  - **`src/lexora/gui/app.py`** — G1 main window hosting pack/unpack/inspect views (G2/G3/G4 metadata feed); all Qt imports lazy, widgets contain zero business logic (pure AppService delegation per ADR-0008). `lexora-gui` console script + `python -m lexora.gui` (`__main__.py`) launch it.
  - **Service file-level ops** — `read_file`/`atomic_write` (temp+fsync+rename mirroring CLI), `pack_file` (optional canonicalize-first pre-pass), `unpack_file` (refusal-before-write parity), `inspect_file`, `verify_file`; new `FileOpError` ↔ exit 3 in the parity map; `run_pack` result enriched with byte counts for view summaries.
  - **Headless launcher bug fixed:** `lexora-gui --help` previously SIGABRT'd on boxes without a display (QApplication constructed before arg handling). `--help`/`--version` now answered BEFORE any Qt import (rc 0), unknown options → rc 2, and `QT_QPA_PLATFORM=offscreen` auto-set when no DISPLAY/WAYLAND_DISPLAY exists. 3 subprocess regression tests added.
  - Suite **132 → 148 passed** (+7 service file-op tests, +5 offscreen widget-driven e2e tests incl. tampered-archive exit-7 banner, +3 launcher tests). Continuity docs reconciled (this entry also closes the Session-27 doc debt: `[gui]` extra landed, golden-parity test shipped, 108→132).
- 2026-10-17 — Session 27 (GUI-M1 scaffold; code committed as `3c94d26`):
  - **Qt probe passed:** PySide6 6.12.0 installs in-container (needs `apt-get install libegl1` for offscreen Qt on Debian 12). GUI-M1 gate satisfied.
  - **`[gui]` optional extra** added to pyproject.toml (`pyside6>=6.6,<7`) per ADR-0008; core install stays Qt-free. New Qt-free package `src/lexora/gui/` with `service.py`: thin-client **AppService** adapter (pure delegation, JobResult shape, bounds mirrors, exception↔exit-code parity, lazy-only Qt worker stub for M2).
  - **Golden-parity test landed** (ADR-0008 binding requirement): byte-identical `.lxz` via AppService vs real CLI subprocess across 5 payloads + committed golden archive; AST-enforced Qt isolation; simulated Qt-absence import test. Suite **108 → 132 passed**.
- 2026-10-17 — Session 26 (P1 closure sweep + GUI decisions):
  - **`pack --block-size` bounds messaging** — out-of-range values (<1 or >LIM-01 8 MiB) now exit 2 with an explicit message before any file is read or written (previously relied on the library silently clamping); CLI_REFERENCE documents the legal range; live-verified both refusals + exact-boundary success.
  - **P1-T5 closed at CLI level** — 7 new `test_cli.py` tests: pack↔unpack round-trip via `cli.main`, block-size bounds (0/negative/>LIM-01/boundary), tampered-archive unpack → exit 7 with no output file (REQ-SEC-004), `unpack --meta` JSON shape. Suite 101 → **108 passed**.
  - **Stale-doc corrections:** FORMAT_LXZ.md banner flipped from pre-ADR "PROPOSED — do not implement" to accurate "v0 EXPERIMENTAL — frozen by ADR-0007, pre-release" (with amendment summary + freeze-gate status); ADR/README.md index rebuilt (was "No ADRs yet" despite 8 files — now full 0001–0008 table); TASK_BREAKDOWN P1-T3 → Landed; PHASES P1 + ROADMAP M1 → In progress with explicit remaining-evidence list (editable-install note, peak-RSS-vs-budget owner verdict). Phase 1 intentionally NOT declared flatly Complete while those two evidence items stand.
  - **ADR-0008 Accepted (delegated): GUI toolkit/packaging/architecture** — resolves OQ-12 (PySide6, `pyside6>=6.6,<7` via optional `[gui]` extra; Tkinter documented fallback) and OQ-13 (same repo; core install stays Qt-free); binds the thin-client architecture (no CLI shelling, exception↔exit-code parity, offscreen-test gate, mandatory golden-parity test before GUI-M1 completion); provisionally answers OQ-14 (format-minimal through GUI-M3). **Zero GUI code exists** — verified before acceptance; DESIGN_GUI.md → Plan v0.2.
- 2026-10-17 — Session 25 (P1 closure polish per NEXT_SESSION task 1):
  - **`canon --meta` audit JSON** — canonicalization now exposes the library's `canonicalize_with_meta` through the CLI: version, applied rules, input/output sizes and SHA-256s as sorted JSON on stdout INSTEAD of payload bytes (payload only via `--out`; with `--meta --out -` stdout stays pure JSON). CLI_REFERENCE updated; 2 new tests.
  - **Public `verify_archive()` API** (`src/lexora/container.py`) — structural+integrity verification without producing payload bytes: reader-rule validation first (REQ-SEC-001), then per-block decode + SHA-256 verdicts (`VerifyResult`). Library-only for now (no CLI surface until requested); groundwork for GUI G4 archive inspector (DESIGN_GUI.md). 3 new tests.
  - **ERROR_HANDLING ↔ shipped exit codes formally reconciled** (global rule 5 rewritten): shipped space frozen at 0/2/3/4/5/6/7; proposed families mapped onto it (E-USAGE→2 … E-INTEGRITY→7, E-INT→5 reserved); code names retained in `ContainerError.code`. CLI_REFERENCE reconciliation note updated to record adoption + the deliberate argparse deviation (usage exits 2, not 1).
  - **Environment hardening:** broken third-party `libtmux` pytest plugin (crashes collection under pytest 9) is now disabled repo-wide via `addopts = "-p no:libtmux"` in pyproject.toml — plain `python3 -m pytest -q` works again with no extra flags.
  - Suite 96 → **101 passed**; linkcheck OK.

- 2026-10-17 — Session 24 (owner delegation + directives "DECIDE UR SELF" / skip Actions / plan GUI):
  - **OQ-11 resolved:** ADR-0007 accepted under the owner's explicit delegation, with three recorded pre-implementation amendments (full 32-byte header checksum ⇒ 128-byte header; 56-byte index entries; 40-byte trailer with 24-byte index digest prefix). `.lxz` v0 container implemented: `src/lexora/container.py` (pack/unpack/read_index; every block zstd-decoded and SHA-256-verified before any output byte; limits enforced pre-allocation; atomic temp+rename writes) + CLI `pack`/`unpack` with new exit code **7** (container refusal), golden-archive vectors under `tests/vectors/lxz_format/`, suite 68 → **96 passed**. `docs/CLI_REFERENCE.md` extended to all five real subcommands. P1-T3/P1-T5 core landed in TASK_BREAKDOWN.
  - **GitHub Actions paused by owner directive** (free-tier minutes exhausted; tracked as OQ-15): `.github/workflows/ci.yml` annotated PAUSED at top (kept intact for later re-enable); README CI badge explicitly flagged as historical; local verification gate (`pytest -q` + linkcheck before every commit) documented in STATUS/README/workflow header.
  - **GUI planned (design only, no code):** `docs/DESIGN_GUI.md` — architecture principle (GUI is a thin client of the tested library API, never a second implementation or CLI shell-out), toolkit proposal (PySide6 w/ Tkinter fallback), parts/screens G1–G8 mapped to existing capabilities, milestones GUI-M1…M3 with acceptance criteria, headless testing strategy, carried-over security limits; new open questions **OQ-12/13/14** registered in DECISIONS.md; linked from docs/index.md. Implementation deferred until the whole CLI app is complete, per owner directive.
  - Environment note: this container had no pytest/package installed (image drift again); `pip install -e .` executed and verified working — STATUS health indicator updated accordingly.

- 2026-10-16 — Session 23 app-build velocity, decision-independent pieces (working branch):
  - `docs/CLI_REFERENCE.md` written — documents ONLY the three real subcommands (`canon`, `zround`, `pipe`) with exact flags, defaults, stderr-vs-stdout behavior, and the tested exit-code table (0/2/3/4/5/6); explicit "Planned but NOT implemented" section keeps `pack`/`unpack` out until OQ-11/ADR-0007 is accepted. Verified against live CLI runs (e.g. `--level 0` → exit 5). Linked from `docs/index.md` (stale "no user-facing functionality" line replaced) and cross-noted in `docs/ERROR_HANDLING.md` scope.
  - **P1-T2 acceptance second half landed:** `tests/test_canonicalize_invariants.py` — property/invariant tests for the whitelist contract (REQ-CAN-003): untouched-BMP codepoint passthrough, seeded printable-ASCII fixed-point, idempotence (REQ-CAN-001), Indic-mark/ZWJ/ZWNJ ordering fuzz (REQ-CAN-005), output-shape checks (valid UTF-8, no BOM, no CR; REQ-CAN-002). All deterministic (fixed seeds). Suite 60 → **68 passed**.
  - Stale claims corrected honestly: this container has a broken third-party `libtmux` pytest plugin reinstalled by image drift — plain `python -m pytest -q` crashes on collection; `-p no:libtmux` passes (68). Earlier "plugin uninstalled" notes in STATUS were true at their time but are no longer reproducible here; CI installs in a clean environment and is unaffected. README Tests badge refreshed 35 → 68 (it had lagged behind the docs it badges).
- 2026-10-16 — Sessions 20–22 app-build velocity (working branch; commits `3e94d57`, `88286b1`, `38bc99d`):
  - **Session 20 (`3e94d57`):** `docs/ADR/ADR-0007-container-v0-freeze.md` drafted — proposed minimal `.lxz` v0 byte-layout freeze with exact layout + verification plan, tracked as **OQ-11** in docs/DECISIONS.md (owner accept/amend/reject is NEXT_SESSION task 0; nothing implemented from PROPOSED specs meanwhile). New CLI subcommand `lexora pipe` — end-to-end baseline flow canon → compress → verify-decompress with cost-accounting line; 5 new tests, suite 35 → **40 passed**.
  - **Sessions 21–22 (`88286b1`, `38bc99d`):** P1-T2 golden vectors landed — `scripts/gen_canon_vectors.py` generates 9 deterministic vectors under `tests/vectors/canonicalization/` (CRLF→LF, Devanagari marks/ZWJ passthrough, ZWNJ passthrough, soft-hyphen removal, declared cp1251 transcode, UTF-8/UTF-16LE BOM handling, empty input, ASCII passthrough), locked byte-exact by `tests/test_canon_vectors.py`; suite now **60 passed**. P1-T6 peak-RSS capture implemented in `benchmarks/harness.py run` (forked child runs the identical encode call; parent samples `/proc/<pid>/status` VmHWM — Linux-only, honest skip reason otherwise; failures recorded, never faked). First bug found and fixed: child received `str` instead of `Path` for the output path (AttributeError on `write_bytes`).
  - **Benchmark artifact R3 (measurement run 2026-10-16, this session):** `python benchmarks/harness.py run --reps 3 --revision 3` on the unchanged Tier-1 corpus (manifest hash `a32240d7…`) produced `benchmarks/results-r3.json` — 12 rows (6 files × zstd19/xz9) plus the first real peak-RSS captures: **zstd19 = 85,956 KiB, xz9 = 35,348 KiB** (largest manifest file, tier label T1-gutenberg-p0 mandatory). This is a harness artifact, **not** a published revision: per protocol §7 an R3 renumber requires a manifest change (corpus bytes are identical to R2) and publication into BENCHMARK_RESULTS.md needs owner review — numbers therefore NOT published yet.
- 2026-10-16 — Session 19 delivery & scope: owner supplied a working GitHub token; Sessions 14–18 commits pushed (`e240af0`) and **merged to hosted `main` via PR #4** (merge commit `0fafef4`); CI verified green on `e240af0`. Token stored only in gitignored `.vault/github_token.txt`; repo scanned — no full token ever committed. **Owner scope decision recorded:** English-only is the build scope for rapid app development; Hindi/Gujarati corpus coverage moved to deferred/future capability across CORPUS_POLICY/STATUS/PROGRESS/NEXT_SESSION.
- 2026-10-16 — Session 18 benchmark Revision **R2** published (manifest regeneration, closes R1's correction note): `benchmarks/MANIFEST.json` rebuilt with per-file rights/language/category folded in from provenance sidecars (new hash `a32240d7…`, supersedes `7d65d09d…`; `verify` 6 files 0 problems; split audit clean). New harness subcommand `corpus-commit` copies the small provenance JSONs into the committed evidence dir `benchmarks/provenance/gutenberg-r0/` (raw texts remain gitignored) so the classification chain no longer lives only in gitignored state. Measured numbers unchanged by design (same corpus bytes; metadata does not enter the measurement path) — R2 block in `docs/BENCHMARK_RESULTS.md` re-publishes them under the corrected manifest with mandatory tier label T1-gutenberg-p0 and still **no ADR-0001 verdict**.
- 2026-10-16 — Session 17 first benchmark revision published: **Revision R1** in `docs/BENCHMARK_RESULTS.md` from the Tier-1 fallback corpus (commit `908698c`: `benchmarks/corpus.py` tiered fetch + harness manifest v2). Measured smoke baselines on 7,124,095 B public-domain English text (tier label T1-gutenberg-p0 mandatory on all figures): Zstd-19 stored 2,139,962 B (ratio 0.3004), XZ-9 stored 2,119,756 B (ratio 0.2975); held-out file ratios 0.2809 / 0.2786; no ADR-0001 verdict issued (corpus ≪ ≥1 GiB protocol target). Evidence artifacts committed: `benchmarks/MANIFEST.json` (hash re-verified at publication), `benchmarks/env.json`, `benchmarks/results-r0.json`; raw corpus texts stay gitignored with provenance sidecars recorded. STATUS/PROGRESS/CORPUS_POLICY/README updated to reflect R1 honestly.
- 2026-10-15 — Session 16 push unblocked (owner supplied a working token): pushed local `main` (`b026d15..7259ee3`) to GitHub, so Sessions 12–15 work (Phase 1 prototype code, benchmark harness, OQ-5/OQ-8 resolution, README badges + CI workflow) is now hosted. First CI run on GitHub Actions: **CI / 7259ee3 / completed / success** — the CI badge in README is now backed by a live passing run. Token used transiently via GIT_ASKPASS only; never persisted.
- 2026-10-15 — Session 15 badges & CI (owner request "update readme file with github badges"):
  - `.github/workflows/ci.yml` — **real** CI workflow (Python 3.12, `pip install -e ".[dev]"`, `pytest -q`, linkcheck). Reverses the earlier "no workflows yet" decision because runnable code + tests now exist (Phase 1 prototype). First-run result will be recorded here once Actions executes it.
  - `README.md` — badge row: CI (points at the real workflow), Tests (static snapshot: 35 passed, re-verified locally), Python 3.12 (matches `requires-python`), License PolyForm Noncommercial (matches `LICENSE`). Footer rewritten from "no badges exist" to explicit badge-provenance statements. Also corrected two stale README blocks ("no implementation code exists yet" and the Features-by-maturity table) that contradicted the Phase 1 code already on `main`.
### Fixed
- 2026-10-16 — Peak-RSS capture bug (P1-T6, commit `38bc99d`): forked child in `benchmarks/harness.py::_peak_rss_kib` was passed `str(out_path)` while the `SYSTEMS` callables use `Path` methods (`write_bytes`/`open`) — every measurement failed with AttributeError. Now passes a `Path`, uses `os._exit(2)` to distinguish encode failures from success, and the skip-reason text matches the actual VmHWM mechanism. Verified end-to-end: real per-system peaks recorded in `benchmarks/results-r3.json`. Also fixed two golden-vector expectation typos in `tests/test_canon_vectors.py` (missing ZWJ; non-canonicalizable codepoint in the REQ-CAN-005 set).
- 2026-10-15 — Test-suite environment: container had accumulated a broken third-party pytest plugin (`libtmux`'s auto-registered plugin crashes under pytest 9.x — marks applied to fixtures). Uninstalled `libtmux`; `python -m pytest -q` now passes cleanly (35 passed). Earlier session claims of "39 passed / 4 skipped" could not be reproduced against current `main` (only 3 test files, 35 tests, no skips); corrected honestly in README.
- 2026-10-15 — Removed dangling "Last verified: commit `816f58f`" reference in README (commit does not exist in this repo's history).
- 2026-10-15 — Session 11 remote reconciliation (no new documents): configured `origin` (credential-free URL), discovered remote `main` had advanced via PR #2 merge (`76476cf`, Batch D landed remotely), performed clean non-ff merge into local `main` (`a1bf3c3`), re-verified linkcheck (OK), and pushed — **hosted `main` now contains Batches A–E**. Token used transiently via GIT_ASKPASS; never persisted to repo or git config.
- 2026-10-15 — Batch E GitHub & release polish (drafted, Session 10; commit `aa266a2` + PR-template fix):
  - `CONTRIBUTING.md` — project-status disclaimer, honesty ground rules, current workflow, branching/PR guidance.
  - `.github/ISSUE_TEMPLATE/design-proposal.yml`, `.github/ISSUE_TEMPLATE/documentation.yml` — structured issue forms (proposal areas, doc-error severity).
  - `.github/pull_request_template.md` — honesty checklist + "verification actually run" table (resolves the dangling reference from `aa266a2`).
  - `docs/RELEASE_PROCESS.md` — release preconditions, proposed versioning scheme (OQ-9 pending formal adoption), rollback policy, explicit non-goals. **No releases or tags exist.**
  - CI workflows and badges intentionally **not created** — no runnable checks exist yet; placeholders prohibited (master prompt §2.10).
- 2026-10-15 — Batch D security & operations documentation (drafted, pending owner review):
  - `SECURITY.md` (root) — vulnerability reporting process; explicit "no guarantees" status; no fabricated contacts or SLAs.
  - `docs/SECURITY_ARCHITECTURE.md` — trust boundaries, asset inventory, REQ-SEC mechanism map.
  - `docs/THREAT_MODEL.md` — STRIDE-based threat register TM-01…TM-13 and attacker profiles.
  - `docs/PRIVACY_AND_DATA_HANDLING.md` — P0–P3 data classification tiers, dictionary leakage policies.
  - `docs/ENCRYPTION_PROFILE.md` — proposed optional AEAD encryption blueprint (Phase 9 gate; Proposed status only).
  - `docs/ERROR_HANDLING.md` — machine-readable error taxonomy, severity levels, fail-closed contract.
  - `docs/LOGGING_AND_DIAGNOSTICS.md` — privacy-safe logging rules, log levels, run manifest format.
  - `docs/TROUBLESHOOTING.md` — symptom → cause → action mapping for the designed system.
  - `docs/runbooks/BENCHMARK_RUNBOOK.md`, `CORRUPTION_TRIAGE.md`, `PERFORMANCE_TRIAGE.md`, `RECOVERY_RUNBOOK.md`.
- 2026-10-15 — Batch A documentation foundation:
  - `README.md` — project overview with honest Implemented/In progress/Planned split; no badges (none applicable).
  - `docs/index.md` — documentation portal organized by reader need.
  - `docs/PROJECT_CHARTER.md` — problem, goals, constraints, non-goals, risks (Draft, pending owner approval).
  - `docs/PRODUCT_REQUIREMENTS.md` — requirements `REQ-ING/CAN/CMP/EXP/FMT/BMK/RES/SEC-*` with priorities and verification methods.
  - `docs/GLOSSARY.md` — canonical terminology.
  - `docs/DECISIONS.md` — ADR index + open questions OQ-1…OQ-10 (includes four blueprint internal conflicts).
  - `docs/ADR/README.md`, `docs/ADR/ADR-0001-template.md` — decision-record system (no ADRs accepted yet).
  - `docs/STATUS.md`, `docs/PROGRESS.md`, `docs/SESSION_LOG.md`, `docs/NEXT_SESSION.md` — session continuity artifacts.
  - `docs/templates/SESSION_NOTE_TEMPLATE.md`, `docs/templates/ADR_TEMPLATE.md`.
  - Root hygiene files: `.editorconfig`, `.gitattributes`, `.gitignore`.
- 2026-10-15 — Documentation audit (Session 1): repository inventory, conflict identification, staged batch plan (A–E). *(Report delivered in conversation; findings persisted into DECISIONS.md.)*

### Changed
- Nothing changed in existing files; `LEXORA_Full_Blueprint_Design_Master_Prompt.md` remains untouched as source of truth.

### Fixed / Removed / Deprecated / Security
- None.

---

*Compatibility impact:* documentation-only; no format/API/data implications.
*Note:* this changelog will gain commit links once commits are created; hashes are recorded only when verified.

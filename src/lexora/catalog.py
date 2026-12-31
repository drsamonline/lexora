"""A queryable compressed archive: SQLite as the index, lexora as the payload store.

What this is, and what it deliberately is not
----------------------------------------------
This is the "compressed database archive" in its first, format-clean form. Documents
are stored as ordinary `.lxz` v0 archives (the frozen format, ADR-0007) in a
content-addressed blob store, and a SQLite database next to them holds the index:
metadata columns you can filter with SQL, an FTS5 table you can full-text search, and
the mapping from each document to its blob.

Why not a new format: `FORMAT_LXDB.md` forbids writing `.lxdb` bytes until the
protocol-scope benchmark closes gate G2, and it is right to — freezing a layout before
the benchmark that would judge it is the sequencing error ADR-0007 avoided for `.lxz`.
Nothing here writes a new byte layout, so the feature ships without pre-empting
ADR-0013. When `.lxdb` lands, it replaces the *storage* under this same index; the
query surface does not change.

Why SQLite for the index rather than our own: the index must be queryable *without*
decompressing the payload, and it must be crash-safe when a process dies mid-write.
SQLite gives both (WAL, atomic commit) in the standard library. The irony is worth
stating plainly: the thing being built is "SQLite-like", and the fastest correct way
to get there is to let SQLite be the index and let lexora be the part SQLite is bad
at — storing the bulk text small.

The invariant that matters
--------------------------
Every byte returned by `get()` is decoded from a `.lxz` archive and then checked
against the blob's SHA-256 before it is handed back. A query never returns bytes that
the container has not verified, for the same reason `unpack` never writes unverified
output (REQ-SEC-004).

Mutation model
--------------
Append-only underneath, mutable on top: a new version of a document is a new row and
a new blob; the previous version is marked superseded; a delete is a tombstone. Nothing
is overwritten in place, so a crash mid-write loses at most the row that was in flight,
and `compact()` is the only operation that removes bytes — which makes it the only
operation that can lose data, and therefore the only one that reports what it removed.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from lexora import __version__, codec_registry
from lexora.container import (
    ContainerError,
    pack as lxz_pack,
    read_index,
    unpack as lxz_unpack,
)

#: v4 (ADR-0029) adds `doc_gram_gap`, the recorded exception set. It is a version bump
#: where ADR-0028's index deliberately was not: the write paths changed behaviour, not
#: only the shape, so a catalog that says "v3" is a catalog whose `add`/`delete` never
#: reconciled a gap row — and the recorded read would answer from an empty set.
#: v5: the `documents` row CARRIES the two byte numbers of its blob
#: (`canonical_bytes`, `stored_bytes`), so the one pass in `stats()` no longer LEFT JOINs
#: `blobs` once per document row. The row shape changed, so this IS a version bump: a
#: catalog that says v4 has the columns only because the migration backfilled them.
SCHEMA_VERSION = 5

# Contentless (`content=''`): FTS5 stores the inverted index only, never a second
# uncompressed copy of the text. Measured on 18.2 MiB of Gutenberg prose this costs
# 6.4 % of the text at detail=column, against 140 % when the body is stored inline.
# detail=column keeps per-column scoping and gives up phrase/NEAR search — positions
# are what the other 32 % buys, and they are not worth it here.
# Contentless tables cannot be DELETEd from, so `compact()` drops and recreates this.
FTS_SCHEMA = (
    "CREATE VIRTUAL TABLE documents_fts USING fts5("
    "path, title, body, content='', detail=column, tokenize='unicode61')"
)

# The CJK index (ADR-0024). Same shape, two deliberate differences:
#
# * `trigram`, because Chinese and Japanese have no spaces and `unicode61` indexes a
#   whole sentence as one token — measured: `中文分词 测试` matched nothing for `中文`.
# * `detail=full`, because under `detail=column` every query longer than three
#   characters is a phrase query and FTS5 REFUSES those outright ("phrase queries are
#   not supported (detail!=full)"). `detail=none` behaves the same way. So the CJK
#   index cannot share the prose index's detail level; it is not a tuning choice.
#
# The cost is real and stated: positions are the other 32 % of the index, and a trigram
# index is larger again. It is paid only by documents whose plugin declares `trigram`.
FTS_TRIGRAM_SCHEMA = (
    "CREATE VIRTUAL TABLE documents_fts_trigram USING fts5("
    "path, title, body, content='', detail=full, tokenize='trigram')"
)

#: Which table a document is indexed into, by the tokenizer its plugin declares. A
#: tokenizer with no table is refused rather than quietly indexed as `unicode61`: a
#: wrong index is a silent zero-result search, which is worse than an error.
TOKENIZER_TABLES: dict[str, str] = {
    "unicode61": "documents_fts",
    "trigram": "documents_fts_trigram",
}
FTS_TABLES: tuple[str, ...] = tuple(TOKENIZER_TABLES.values())
DEFAULT_TOKENIZER = "unicode61"

#: The trigram floor (ADR-0024): the tokenizer indexes three-character sequences, so a
#: query of one or two characters cannot match ANY row of the trigram index. That is a
#: property of the tokenizer and it is measured, not assumed — the test suite queries
#: the FTS table directly to keep it true.
TRIGRAM_FLOOR = 3

#: The fallback of last resort for a short query: a substring scan over the live
#: documents that the trigram index holds. It is a scan, not an index, so it is bounded
#: in documents — and when the bound bites, `Catalog.last_search_truncated` says so
#: rather than letting a partial answer look like a complete one. Since schema v3 the
#: scan only covers documents the gram index below does not hold yet (a catalog built
#: before v3 that has not been backfilled, or a blob that failed verification).
SHORT_QUERY_SCAN_LIMIT = 1000

#: The longest query the gram index can answer: the trigram floor minus one. A gram is
#: one character (a unigram) or two (a bigram) of the case-folded path, title or text,
#: so a query of length 1 or 2 matches a gram EXACTLY — the same answer a substring test
#: would give, and the same answer the scan gave, without reading a single blob.
SHORT_QUERY_GRAM_MAX = TRIGRAM_FLOOR - 1

#: One row per (gram, document), for the documents the trigram index holds. Keyed
#: gram-first because every query is "which documents hold this gram", and `WITHOUT
#: ROWID` makes that key the storage instead of a second copy of it. Unigrams and
#: bigrams share the table: a query says its own length, so the two cannot be confused.
GRAM_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS doc_grams ("
    " gram TEXT NOT NULL,"
    " doc_id INTEGER NOT NULL,"
    " PRIMARY KEY (gram, doc_id)) WITHOUT ROWID"
)

#: The one index `doc_grams` needs that its primary key cannot provide. The table is keyed
#: gram-first (`PRIMARY KEY (gram, doc_id)`, `WITHOUT ROWID`), which is right for every
#: query — they all ask "which documents hold this gram" — and wrong for the one write that
#: filters on the second key column: `_grams_delete`'s `DELETE ... WHERE doc_id = ?`.
#: Measured on the v3 shape before this existed: the statement planned as `SCAN doc_grams`,
#: and its work grew with the CORPUS rather than with the document — 7 SQLite VM steps on a
#: 192-row table against 35 on 1,127 rows, for the same 60-gram document. With the index it
#: plans as `SEARCH doc_grams USING COVERING INDEX doc_grams_by_doc (doc_id=?)` and measures
#: 4 VM steps at both sizes. The numbers are in `benchmarks/results-compact-rebuild.json`
#: (`grams_walk`) and the decision is ADR-0028.
GRAM_DOC_INDEX_SCHEMA = (
    "CREATE INDEX IF NOT EXISTS doc_grams_by_doc ON doc_grams(doc_id)"
)

#: The statement `_grams_delete` runs, named so that a test can plan the statement the code
#: actually ships rather than a copy of it. A test that planned its own copy of the SQL would
#: stay green if the shipped one changed.
GRAMS_DELETE_SQL = "DELETE FROM doc_grams WHERE doc_id = ?"

#: How many `(gram, doc_id)` pairs one `INSERT` statement carries. The gram loop used to run
#: one statement per distinct gram (`executemany`), which at 65 documents was 49 executions
#: and 1,127 of one `add()`'s 1,496 VM steps — 76.5% (measured 2026-12-30, tests/test_add_cost.py).
#: A multi-row `VALUES` list puts the whole document's grams in one statement, so the fixed
#: per-statement cost is paid once rather than once per gram. 100 pairs is 200 bound
#: parameters, well under SQLite's variable limit (999 even on the oldest builds), and a
#: document with more grams than that is chunked rather than refused.
GRAM_INSERT_CHUNK = 100


@functools.lru_cache(maxsize=32)
def _gram_insert_sql(rows: int) -> str:
    """The `INSERT OR IGNORE` for `rows` (gram, doc_id) pairs — one text per chunk size.

    Built once per size and cached: the statement text is the same for every document, so
    rebuilding it per write would be paying Python for work SQLite has already seen.
    """
    return (
        "INSERT OR IGNORE INTO doc_grams(gram, doc_id) VALUES "
        + ",".join(["(?, ?)"] * rows)
    )


#: The statement `_gram_rowids` runs — the short-query read path — named for the same reason
#: `GRAMS_DELETE_SQL` is: the probe plans the statement the code ships, not a copy of it.
#:
#: It is a `CROSS JOIN` on purpose, and that is a planner hint, not a semantic choice: with a
#: plain `JOIN` SQLite drives from `documents_live` and walks **every live document**, probing
#: `doc_grams_by_doc` once per document, so the cost of a one- or two-character query grew with
#: the corpus (measured 2026-12-17: 33 / 131 / 467 VM steps at 3 / 17 / 65 live documents, for a
#: gram one document holds). `CROSS JOIN` pins the loop order, so `doc_grams` is searched by its
#: primary key and each posting row is checked against `documents` — 19 steps at all three
#: corpus sizes. The rows are identical either way; see ADR-0028's lookup section.
GRAMS_LOOKUP_SQL = (
    "SELECT g.doc_id FROM doc_grams g CROSS JOIN documents d"
    " WHERE d.doc_id = g.doc_id AND g.gram = ?"
    " AND d.deleted = 0 AND d.superseded = 0"
)
#: The live trigram documents. One definition, shared by the gram index's backfill, the
#: short-query scan and the uncovered probe, so no two of them can disagree about which
#: documents the short-query path is responsible for.
LIVE_TRIGRAM_WHERE = (
    " FROM documents d JOIN blobs b ON b.sha256 = d.blob_sha256"
    " WHERE d.deleted = 0 AND d.superseded = 0 AND d.tokenizer = 'trigram'"
)

#: Schema v4 (ADR-0029): the live trigram documents the gram index does NOT hold, recorded
#: instead of re-derived. `_gram_uncovered()` used to answer this by walking every live
#: document on EVERY short query — a set difference no index can answer, measured at 15.23
#: SQLite VM steps per live document (990 steps at 65 documents) against 16 steps flat for a
#: seek of this table. The table is expected to be EMPTY in an ordinary catalog, which is why
#: the read stops being a function of the corpus while the corpus is the only thing that grows.
GRAM_GAP_SCHEMA = "CREATE TABLE IF NOT EXISTS doc_gram_gap (doc_id INTEGER PRIMARY KEY)"

#: The half the insert cannot do: a document that is no longer in the set's meaning has to
#: LEAVE it, and a document that is gone must not leave a row behind. Run first, always.
GRAM_GAP_CLEAR_SQL = "DELETE FROM doc_gram_gap WHERE doc_id = ?"

#: The one statement a document write runs, in place of toggling a flag: it reconciles the
#: document's gap row FROM THE TRUTH — in the set exactly when the document is live, trigram-
#: tokenised and holds no gram. Reconciling rather than toggling is ADR-0029's first rule: a
#: toggle needs every write path to know which direction it is moving in, a reconcile only
#: needs to be called. The failure that remains is therefore a MISSED call site, not a wrong
#: rule — which is why the derived walk stays as the suite's oracle and the differential test
#: is written to go red on a missed call rather than to assert the happy path.
GRAM_GAP_RECONCILE_SQL = (
    "INSERT OR IGNORE INTO doc_gram_gap(doc_id) SELECT d.doc_id"
    " FROM documents d JOIN blobs b ON b.sha256 = d.blob_sha256"
    " WHERE d.deleted = 0 AND d.superseded = 0 AND d.tokenizer = 'trigram'"
    " AND d.doc_id = ?"
    " AND NOT EXISTS (SELECT 1 FROM doc_grams g WHERE g.doc_id = d.doc_id)"
)

#: The recorded read that replaced the walk. `CROSS JOIN` pins the loop order to the gap table
#: (the same planner hint `GRAMS_LOOKUP_SQL` uses): the gap is expected to be empty, so the seek
#: must not be turned into a scan of `documents` by a planner that prefers the bigger table
#: first. Same columns, same order, same `LIMIT` contract as the statement it replaced, so
#: `_short_query()` and `stats()` are untouched (ADR-0029).
GRAM_GAP_READ_SQL = (
    "SELECT d.doc_id, d.path, d.title, d.blob_sha256, b.archive_rel"
    " FROM doc_gram_gap g CROSS JOIN documents d"
    " JOIN blobs b ON b.sha256 = d.blob_sha256"
    " WHERE d.doc_id = g.doc_id AND d.deleted = 0 AND d.superseded = 0"
    " AND d.tokenizer = 'trigram'"
    " ORDER BY d.doc_id LIMIT ?"
)

#: The COUNT half of the same recorded set. `stats()` was the last read path still paying for
#: the corpus after ADR-0029: it answered `gram_index.uncovered` with its own derived `COUNT(*)`
#: over `documents`, i.e. the very set difference the query path had stopped running. It is the
#: same rows as `GRAM_GAP_READ_SQL` — same predicate, same `blobs` join, so the two reads cannot
#: disagree about which documents count — with no `LIMIT`, because `stats()` reports a total
#: rather than a truncated answer.
GRAM_GAP_COUNT_SQL = (
    "SELECT COUNT(*) FROM doc_gram_gap g CROSS JOIN documents d"
    " JOIN blobs b ON b.sha256 = d.blob_sha256"
    " WHERE d.doc_id = g.doc_id AND d.deleted = 0 AND d.superseded = 0"
    " AND d.tokenizer = 'trigram'"
)

#: The DERIVED arm of `gram_index.documents`, kept as the suite's oracle and no longer run by
#: `stats()`. That count is `COUNT(DISTINCT doc_id) FROM doc_grams`: a covering scan of every
#: posting row, because `doc_grams` is `WITHOUT ROWID` and keyed gram-first, so "which
#: documents" is a walk of the whole table. Measured on the 65-document shape ADR-0029 quotes:
#: 486 / 1,644 / 6,321 VM steps at 5 / 17 / 65 live documents, against 9 steps flat for
#: `grams` (the same table's `COUNT(*)`). The shipped answer is the arithmetic of two numbers
#: `stats()` already has — the live trigram documents (`by_tokenizer['trigram']`, one scan of
#: `documents` the report already paid for) minus the recorded gap (`GRAM_GAP_COUNT_SQL`,
#: a seek of an empty set). The two cannot disagree while the gap set is true, and the
#: differential test compares them after every write path the catalog has.
GRAM_COVERED_COUNT_SQL = "SELECT COUNT(DISTINCT doc_id) AS n FROM doc_grams"

#: The question a short query has to answer before it may trust the gram index alone: which
#: live trigram documents hold **no** gram at all? Since schema v4 the SHIPPED answer is
#: `GRAM_GAP_READ_SQL`; the statements below are the DERIVED arm, kept as the suite's oracle
#: (ADR-0029's second rule) and no longer run on a query path. It is a set difference between `documents`
#: and `doc_grams(doc_id)`, so it cannot be answered from an index — `doc_grams_by_doc` says
#: "does THIS document have grams", once per document, and the walk is the corpus either way.
#: That is measured, not assumed: `measure_uncovered_walk()` in the gram-index probe carries
#: the before and after arms, and ADR-0028 quotes them.
#:
#: `_gram_uncovered` used to run `..._COUNT_SQL` and then `..._ROWS_SQL`, i.e. it walked the
#: live documents twice on every short query, for a total that was only ever compared against
#: the limit. It now runs `..._ROWS_SQL` alone, one row beyond the limit, so a truncated answer
#: is known from the rows themselves. The count statement is kept because the probe plans the
#: statement that was retired, the same way it plans `GRAMS_LOOKUP_SQL`.
GRAMS_UNCOVERED_WHERE = LIVE_TRIGRAM_WHERE + (
    " AND NOT EXISTS (SELECT 1 FROM doc_grams g WHERE g.doc_id = d.doc_id)"
)
GRAMS_UNCOVERED_COUNT_SQL = "SELECT COUNT(*)" + GRAMS_UNCOVERED_WHERE
GRAMS_UNCOVERED_ROWS_SQL = (
    "SELECT d.doc_id, d.path, d.title, d.blob_sha256, b.archive_rel"
    + GRAMS_UNCOVERED_WHERE
    + " ORDER BY d.doc_id LIMIT ?"
)
#: The one pass over `documents` that answers the whole report. `stats()` used to walk the same
#: table three times — the deleted/superseded flags (663 VM steps at 65 documents), the live
#: sums over `blobs` (864) and the tokenizer histogram (944), 2,471 steps to read one table
#: once. One grouped scan answers all three: the GROUP BY key carries the tokenizer and the
#: two flags, so `COUNT(*)` is each group's size and the byte sums come from the same row.
#: `LEFT JOIN` on purpose: `foreign_keys=ON` makes every document's blob a certainty, so the
#: join is a lookup that cannot miss, and the left join keeps the document totals if a
#: catalog were ever hand-repaired into the state the foreign key forbids.
#: The byte sums come off the DOCUMENT row, not a LEFT JOIN to `blobs`: the join was a
#: lookup per document row, 788 of the pass's 1,862 VM steps at 65 documents (the pass
#: without it was 1,074). Carrying the two numbers on `documents` (schema v5) costs 4 VM
#: steps on `add()` and nothing in pages, and brings the pass to 1,470 and the whole
#: report to 1,533. They are copied from the blob at insert and the blob is immutable per
#: SHA-256, so the copy cannot drift; an older catalog is backfilled on open.
#: MEASURED 2026-12-29, the question the row left open: would a RECORDED aggregate — one
#: row per (tokenizer, deleted, superseded) group with its count and two byte sums, moved
#: on every write the way the blob totals in `meta` are — be cheaper than this pass? The
#: read says yes (14 VM steps for the table, 38 with four groups, against 1,470 here), but
#: every write pays for it: 47 VM steps for the upsert an `add()` would do, 37 for the
#: move a supersede or a delete would do (84 either way), and a 1,497-step backfill on the
#: first open of an older catalog. That is ~31 writes per `stats()` call before it breaks
#: even, and `stats()` is a report the CLI runs once per verb (`lexora db init`,
#: `lexora db stats` — two call sites, none in the GUI). Not taken: the pass stays, and
#: `tests/test_stats_report.py` holds the measurement and fails if a `doc_aggregates`
#: table is put in the schema.
STATS_DOCUMENT_PASS_SQL = (
    "SELECT d.tokenizer AS tokenizer, d.deleted AS deleted, d.superseded AS superseded,"
    " COUNT(*) AS n,"
    " COALESCE(SUM(d.canonical_bytes), 0) AS canonical,"
    " COALESCE(SUM(d.stored_bytes), 0) AS stored"
    " FROM documents d"
    " GROUP BY d.tokenizer, d.deleted, d.superseded"
)
#: The one number the one pass cannot answer: how many blobs the store holds and what they
#: weigh, DEAD DOCUMENTS INCLUDED. It cannot be folded into the pass over `documents` — a
#: blob whose every document is dead is still in `blobs`, and only `compact()` removes it —
#: so it is a walk of `blobs` (273 VM steps at 65 blobs, ~4.2 a row, growing with the table).
#: MEASURED 2026-12-26, the question the row left open: a covering index on
#: `blobs(stored_bytes)` turns the plan into `SCAN blobs USING COVERING INDEX blobs_stored`
#: and changes the VM steps by NOTHING (273 at 65 blobs with and without it), while it adds
#: 5 VM steps to every `INSERT INTO blobs` (32 -> 37) and a page to the index (4,096 B at 65
#: blobs against the table's 24,576 B). An index that saves no steps and costs the write is
#: not taken: `tests/test_stats_report.py` holds the measurement and fails if it goes back.
STATS_BLOBS_SQL = (
    "SELECT COUNT(*) AS n, COALESCE(SUM(stored_bytes),0) AS stored FROM blobs"
)
#: The two `meta` keys that RECORD what `STATS_BLOBS_SQL` walks: how many blobs the store
#: holds and how many stored bytes they weigh, dead documents included. The walk was the
#: last one left in the report (273 VM steps at 65 blobs, ~4.2 a row, growing with the
#: table), so the totals are recorded instead and moved in the same transaction as the row
#: they describe: `add()` inserts a blob (only when the insert is not the dedupe no-op) and
#: `compact()` deletes the orphans. An existing catalog is backfilled on open, from the walk
#: itself. `STATS_BLOBS_SQL` is kept as the suite's ORACLE, the way ADR-0029 holds the
#: recorded gram gap to the corpus: the recorded numbers are compared against the walk after
#: every write path, so a counter that drifts turns the suite red instead of the report lying.
BLOB_COUNT_META_KEY = "blob_count"
BLOB_STORED_META_KEY = "blob_stored_bytes"
INDEX_NAME = "catalog.sqlite"
BLOB_DIR = "blobs"


class CatalogError(Exception):
    """Index or store failure. Distinct from ContainerError (payload) on purpose."""


@dataclass(frozen=True)
class Hit:
    """One search result. `text` is None unless the caller asked for the payload."""

    doc_id: int
    path: str
    version: int
    title: str | None
    metadata: dict
    canonical_bytes: int
    stored_bytes: int
    codec: str
    blob_sha256: str
    text: str | None = None

    def as_dict(self) -> dict:
        out = {
            "doc_id": self.doc_id,
            "path": self.path,
            "version": self.version,
            "title": self.title,
            "metadata": self.metadata,
            "canonical_bytes": self.canonical_bytes,
            "stored_bytes": self.stored_bytes,
            "codec": self.codec,
            "blob_sha256": self.blob_sha256,
        }
        if self.text is not None:
            out["text"] = self.text
        return out


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Catalog:
    """A directory holding `catalog.sqlite` plus a `blobs/` tree of `.lxz` archives."""

    def __init__(self, root: str | os.PathLike, *, create: bool = False) -> None:
        self.root = Path(root)
        self.index_path = self.root / INDEX_NAME
        self.blob_root = self.root / BLOB_DIR
        if not self.index_path.exists():
            if not create:
                raise CatalogError(
                    f"no catalog at {self.root} (run `lexora db init --root {self.root}`)"
                )
            self.root.mkdir(parents=True, exist_ok=True)
            self.blob_root.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.index_path))
        self._conn.row_factory = sqlite3.Row
        # Set by `_short_query_scan`: True when the last search could only look at part
        # of the CJK documents. Reset at the start of every `search()`.
        self.last_search_truncated = False
        # WAL: a reader can query while a writer appends, and a crash rolls back to
        # the last committed transaction instead of leaving a half-written index.
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        if create:
            self._create_schema()
        else:
            # An existing catalog is brought forward on OPEN, not only on create: the
            # verbs that matter (`add`, `search`) never call `_create_schema()`, so a
            # migration that lived there would only ever run on a brand-new directory.
            self._migrate()

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Catalog:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _create_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key   TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS blobs (
                    sha256          TEXT PRIMARY KEY,
                    archive_rel     TEXT NOT NULL,
                    archive_sha256  TEXT NOT NULL,
                    canonical_bytes INTEGER NOT NULL,
                    stored_bytes    INTEGER NOT NULL,
                    codec           TEXT NOT NULL,
                    created_at      TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS documents (
                    doc_id      INTEGER PRIMARY KEY AUTOINCREMENT,
                    path        TEXT NOT NULL,
                    version     INTEGER NOT NULL,
                    deleted     INTEGER NOT NULL DEFAULT 0,
                    superseded  INTEGER NOT NULL DEFAULT 0,
                    blob_sha256 TEXT NOT NULL REFERENCES blobs(sha256),
                    title       TEXT,
                    metadata    TEXT NOT NULL DEFAULT '{}',
                    added_at    TEXT NOT NULL,
                    tokenizer   TEXT NOT NULL DEFAULT 'unicode61',
                    canonicalizer_version TEXT,
                    canonical_bytes INTEGER NOT NULL DEFAULT 0,
                    stored_bytes    INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(path, version)
                );
                CREATE INDEX IF NOT EXISTS documents_path ON documents(path);
                CREATE INDEX IF NOT EXISTS documents_live
                    ON documents(deleted, superseded);
                CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts
                    USING fts5(path, title, body, content='', detail=column,
                               tokenize='unicode61');
                CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts_trigram
                    USING fts5(path, title, body, content='', detail=full,
                               tokenize='trigram');
                """
            )
            self._conn.execute(GRAM_SCHEMA)
            self._conn.execute(GRAM_DOC_INDEX_SCHEMA)
            self._conn.execute(GRAM_GAP_SCHEMA)
            self._migrate()
            self._conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            self._conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('lexora_version', ?)",
                (__version__,),
            )

    def _migrate(self) -> None:
        """Bring a schema-v1 catalog forward in place (ADR-0024).

        `CREATE TABLE IF NOT EXISTS` above does nothing to a table that already exists,
        so the two new columns arrive by `ALTER TABLE`. A migration that made a user
        re-ingest their documents would not be a migration, and the tokenizer of an
        existing document is not unknown: every one of them was indexed with
        `unicode61`, which is exactly the column default.
        """
        columns = {
            row["name"] for row in self._conn.execute("PRAGMA table_info(documents)")
        }
        if not columns:
            return  # no catalog here yet; `_create_schema()` builds the v2 shape
        tables = {
            row["name"]
            for row in self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        with self._conn:
            if "tokenizer" not in columns:
                self._conn.execute(
                    "ALTER TABLE documents ADD COLUMN tokenizer TEXT NOT NULL"
                    " DEFAULT 'unicode61'"
                )
            if "canonicalizer_version" not in columns:
                self._conn.execute(
                    "ALTER TABLE documents ADD COLUMN canonicalizer_version TEXT"
                )
            if "canonical_bytes" not in columns or "stored_bytes" not in columns:
                # v5: the two byte numbers the blob holds, copied onto the document row so
                # `stats()` does not LEFT JOIN `blobs` per document row. Backfilled from
                # the blob each document names — a migration that made a user re-ingest
                # their documents would not be a migration.
                for column in ("canonical_bytes", "stored_bytes"):
                    if column not in columns:
                        self._conn.execute(
                            f"ALTER TABLE documents ADD COLUMN {column}"
                            " INTEGER NOT NULL DEFAULT 0"
                        )
                self._backfill_document_bytes()
            if "documents_fts_trigram" not in tables:
                self._conn.execute(FTS_TRIGRAM_SCHEMA)
            if "doc_grams" not in tables:
                # v3: the short-query gram index (ADR-0024's bigram pre-segmentation).
                # A catalog that already holds CJK documents gets it BACKFILLED here,
                # on open — the same rule the tokenizer column follows: a migration
                # that made a user re-ingest their documents would not be a migration.
                self._conn.execute(GRAM_SCHEMA)
                self._conn.execute(GRAM_DOC_INDEX_SCHEMA)
                self._backfill_grams()
            # ADR-0028: the delete's index, on every open and not only on create. A v3
            # catalog already holds the table and its rows, so there is no data to rewrite
            # and no reason to make the owner re-ingest: `CREATE INDEX IF NOT EXISTS`
            # builds it once, here, and is a no-op after that. It is deliberately NOT a
            # schema version bump — the shape of the rows did not change, and a version
            # that says "v4" for an index nobody has to act on would be a lie about cost.
            self._conn.execute(GRAM_DOC_INDEX_SCHEMA)
            # ADR-0029 / schema v4: the recorded exception set. Creating the table on a v3
            # catalog is not enough — an empty table says "every live document holds grams",
            # which is a SILENT wrong answer for the one document that does not. So the same
            # pass that builds it reconciles one row per live document from the truth, and
            # no document is re-ingested: `_backfill_grams()` above has already given the
            # older ones their grams, and the reconcile records whatever is still missing
            # (a blob that failed verification, for instance).
            if "doc_gram_gap" not in tables:
                self._conn.execute(GRAM_GAP_SCHEMA)
                self._reconcile_gram_gap_all()
            # The version is part of the migration, not a cosmetic stamp: a catalog
            # that has the v2 shape and says v1 is a catalog nobody can reason about.
            self._conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            # The recorded blob totals: two counters beside `schema_version`, seeded from
            # the walk on the first open of an older catalog and moved by `add()` and
            # `compact()` from then on. Not a schema version bump — no row changed shape.
            self._ensure_blob_totals()

    def _blob_totals(self) -> tuple[int, int]:
        """The recorded blob totals: (how many blobs, how many stored bytes)."""
        rows = {
            row["key"]: row["value"]
            for row in self._conn.execute(
                "SELECT key, value FROM meta WHERE key IN (?, ?)",
                (BLOB_COUNT_META_KEY, BLOB_STORED_META_KEY),
            )
        }
        try:
            return int(rows[BLOB_COUNT_META_KEY]), int(rows[BLOB_STORED_META_KEY])
        except (KeyError, ValueError) as exc:
            raise CatalogError(
                "the recorded blob totals are missing from `meta` — this catalog was"
                " opened without `_ensure_blob_totals()` backfilling them from `blobs`"
            ) from exc

    def _bump_blob_totals(self, blobs: int, stored: int) -> None:
        """Move the recorded blob totals by (blobs, stored bytes) in the caller's transaction.

        An UPDATE of a row that must already be there rather than an upsert on purpose: a
        counter that was never seeded is a migration that did not run, and creating it
        from a delta would record the delta as the total.
        """
        for key, delta in ((BLOB_COUNT_META_KEY, blobs), (BLOB_STORED_META_KEY, stored)):
            cur = self._conn.execute(
                "UPDATE meta SET value = CAST(value AS INTEGER) + ? WHERE key = ?",
                (delta, key),
            )
            if cur.rowcount != 1:
                raise CatalogError(f"no recorded blob total under `{key}` to move")

    def _ensure_blob_totals(self) -> None:
        """Backfill the recorded blob totals on open, from the walk itself.

        Runs on every open (through `_migrate`) and is a no-op once both keys are there, so
        a catalog written before the counters existed is seeded the first time it is
        opened and a user never has to re-ingest anything.
        """
        present = {
            row["key"]
            for row in self._conn.execute(
                "SELECT key FROM meta WHERE key IN (?, ?)",
                (BLOB_COUNT_META_KEY, BLOB_STORED_META_KEY),
            )
        }
        if present == {BLOB_COUNT_META_KEY, BLOB_STORED_META_KEY}:
            return
        row = self._conn.execute(STATS_BLOBS_SQL).fetchone()
        for key, value in (
            (BLOB_COUNT_META_KEY, row["n"] or 0),
            (BLOB_STORED_META_KEY, row["stored"] or 0),
        ):
            self._conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                (key, str(int(value))),
            )

    def _backfill_document_bytes(self) -> None:
        """Fill the two carried byte columns on an older catalog, from the blob it names.

        Runs inside the migration's transaction, once, when the columns are added. A
        document whose blob row is somehow missing keeps 0 — the same answer the LEFT
        JOIN gave a missing blob (COALESCE over NULL), so the backfill cannot turn a
        hand-repaired catalog into a different report.
        """
        self._conn.execute(
            "UPDATE documents SET"
            " canonical_bytes = COALESCE((SELECT b.canonical_bytes FROM blobs b"
            "   WHERE b.sha256 = documents.blob_sha256), 0),"
            " stored_bytes = COALESCE((SELECT b.stored_bytes FROM blobs b"
            "   WHERE b.sha256 = documents.blob_sha256), 0)"
        )

    @staticmethod
    def _table_for(tokenizer: str) -> str:
        """The FTS table for `tokenizer`, or a refusal naming the ones there are."""
        try:
            return TOKENIZER_TABLES[tokenizer]
        except KeyError:
            raise CatalogError(
                f"no index for tokenizer {tokenizer!r}; this catalog can index "
                f"{', '.join(sorted(TOKENIZER_TABLES))} (ADR-0024). Indexing it as "
                "`unicode61` would return nothing and say nothing."
            ) from None

    # -- payload store -----------------------------------------------------

    def _fts_insert(
        self, doc_id: int, path: str, title: str | None, body: str,
        tokenizer: str = DEFAULT_TOKENIZER,
    ) -> None:
        table = self._table_for(tokenizer)
        self._conn.execute(
            f"INSERT INTO {table}(rowid, path, title, body) VALUES (?,?,?,?)",
            (doc_id, path, title or "", body),
        )

    def _fts_delete(self, doc_id: int, path: str, title: str | None, body: str,
                    tokenizer: str = DEFAULT_TOKENIZER) -> None:
        """Remove one row from a contentless FTS table.

        Contentless tables cannot `DELETE`; FTS5 requires the original column values
        back, which is why the body is decoded from its blob here. Callers treat this
        as best-effort: a stale index row is harmless (search joins on live rows, and the
        row itself is what makes `compact()` see a stale posting and rebuild), whereas
        failing an `add` because an old blob went missing would not be.
        """
        table = self._table_for(tokenizer)
        self._conn.execute(
            f"INSERT INTO {table}({table}, rowid, path, title, body)"
            " VALUES ('delete', ?, ?, ?, ?)",
            (doc_id, path, title or "", body),
        )

    # -- the short-query gram index (ADR-0024) ------------------------------

    @staticmethod
    def _grams(text: str) -> set[str]:
        """Every one- and two-character sequence of `text`, case-folded.

        Folding first is what makes an index lookup the same question the scan asked:
        the scan compares `needle.casefold()` against `haystack.casefold()`, so a gram
        is a slice of the FOLDED text, not of the text.
        """
        folded = text.casefold()
        grams = set(folded)
        grams.update(folded[i:i + 2] for i in range(len(folded) - 1))
        return grams

    def _grams_insert(self, doc_id: int, path: str, title: str | None, body: str,
                      tokenizer: str = DEFAULT_TOKENIZER) -> None:
        """Record a document's grams — only for documents the trigram index holds.

        A `unicode61` document is the prose index's job: it indexes whole words, so a
        one- or two-character query against it is a word query the index answers, and
        giving it grams would answer for a document the short-query path never asked
        about.
        """
        if tokenizer != "trigram":
            self._reconcile_gram_gap(doc_id)
            return
        grams = sorted(self._grams(path) | self._grams(title or "") | self._grams(body))
        for start in range(0, len(grams), GRAM_INSERT_CHUNK):
            chunk = grams[start:start + GRAM_INSERT_CHUNK]
            self._conn.execute(
                _gram_insert_sql(len(chunk)),
                [value for gram in chunk for value in (gram, doc_id)],
            )
        # ADR-0029 call site 1 of 6: a document that just gained grams leaves the exception
        # set. Called from `add()` and from `_backfill_grams()` too, so both are covered here
        # rather than twice — one reconcile per document write is the price the ADR states.
        self._reconcile_gram_gap(doc_id)

    def _reconcile_gram_gap(self, doc_id: int) -> None:
        """Make this document's gap row say what the truth says (ADR-0029).

        Clear, then re-derive — never toggle. Idempotent by construction, so a path that
        calls it twice is slow and still right, and a path that forgets to call it is the
        only failure mode the design has. `tests/test_gram_gap.py` compares this against
        the derived walk after every mutation precisely because that failure is silent.
        """
        self._conn.execute(GRAM_GAP_CLEAR_SQL, (doc_id,))
        self._conn.execute(GRAM_GAP_RECONCILE_SQL, (doc_id,))

    def _reconcile_gram_gap_all(self) -> None:
        """Reconcile every live document — the schema-v4 migration pass, and only that.

        Called from `_migrate()` when the table is created, never on a query path: the
        whole point of recording the set is that no read pays for the corpus.
        """
        rows = list(self._conn.execute(
            "SELECT doc_id FROM documents WHERE deleted = 0 AND superseded = 0"
        ))
        for row in rows:
            self._reconcile_gram_gap(row["doc_id"])

    def _grams_delete(self, doc_id: int) -> None:
        """Drop one document's grams. Bounded by that document's own rows — see ADR-0028."""
        self._conn.execute(GRAMS_DELETE_SQL, (doc_id,))
        # ADR-0029 call site 2 of 6, and the one `_unindex`, `add()` and `delete()` reach:
        # the document may now hold no gram at all, and whether it belongs in the exception
        # set depends on the flags the caller has ALREADY written (both callers set
        # `superseded`/`deleted` before calling `_unindex`, so the truth is settled here).
        self._reconcile_gram_gap(doc_id)

    def _gram_rowids(self, folded: str) -> set[int]:
        """Documents holding `folded` as a gram. Exact for a needle of length 1 or 2.

        The statement is `GRAMS_LOOKUP_SQL`, named so the probe can plan what ships. Its loop
        order is pinned to `doc_grams` on purpose — see the constant's comment and ADR-0028.
        """
        return {
            row["doc_id"] for row in self._conn.execute(GRAMS_LOOKUP_SQL, (folded,))
        }

    #: The live trigram documents, and how many there are. Shared by the gram index's
    #: backfill and the scan so the two can never disagree about which documents the
    #: short-query path is responsible for.
    _LIVE_TRIGRAM_WHERE = LIVE_TRIGRAM_WHERE

    def _live_trigram_rows(self, limit: int | None = None) -> tuple[list, int]:
        total = self._conn.execute(
            "SELECT COUNT(*)" + self._LIVE_TRIGRAM_WHERE
        ).fetchone()[0]
        sql = (
            "SELECT d.doc_id, d.path, d.title, d.blob_sha256, b.archive_rel"
            + self._LIVE_TRIGRAM_WHERE
            + " ORDER BY d.doc_id"
        )
        if limit is None:
            return list(self._conn.execute(sql)), total
        return list(self._conn.execute(sql + " LIMIT ?", (limit,))), total

    def _gram_uncovered(self) -> tuple[list, int]:
        """Live trigram documents with no grams yet, and how many there are at least.

        Since schema v4 this is a SEEK of `doc_gram_gap`, not a walk of the corpus
        (ADR-0029): the read used to cost 15.23 SQLite VM steps per live document on every
        short query — 990 steps at 65 documents — and now costs 16 at any size, because the
        set it reads is empty in an ordinary catalog. `_gram_uncovered_derived()` is the
        same question answered from `documents` and `doc_grams`, kept as the suite's oracle.

        The contract is unchanged, which is why `_short_query()` and `stats()` are untouched:
        one statement, `SHORT_QUERY_SCAN_LIMIT + 1` rows, so the extra row is what proves the
        limit bit and the total is exact up to the limit and "more than the limit" beyond it.
        """
        rows = self._conn.execute(
            GRAM_GAP_READ_SQL, (SHORT_QUERY_SCAN_LIMIT + 1,)
        ).fetchall()
        return list(rows[:SHORT_QUERY_SCAN_LIMIT]), len(rows)

    def _gram_uncovered_count(self) -> int:
        """How many live trigram documents hold no gram — the RECORDED total, not a walk.

        `stats()` was the one read path ADR-0029 left alone: it kept its own derived
        `COUNT(*)` over `documents`, so the corpus walk survived in the reporting surface
        after it had been priced out of the query surface. It now seeks `doc_gram_gap`, the
        set that is empty in an ordinary catalog — flat in the corpus, like the query path.
        `_gram_uncovered_count_derived()` is the same number answered from the truth.
        """
        return self._conn.execute(GRAM_GAP_COUNT_SQL).fetchone()[0]

    def _gram_uncovered_count_derived(self) -> int:
        """The derived arm of the same count — the oracle, not a read path.

        `GRAMS_UNCOVERED_COUNT_SQL` is the statement `stats()` used to inline. It is kept
        here so the suite can assert the recorded total equals it in every state a catalog
        can be in, and can prove the comparison goes red on a missed reconcile.
        """
        return self._conn.execute(GRAMS_UNCOVERED_COUNT_SQL).fetchone()[0]

    def _gram_covered_count_derived(self) -> int:
        """The derived arm of `gram_index.documents` — the oracle, not a read path.

        `GRAM_COVERED_COUNT_SQL` is the statement `stats()` used to run. It is kept so the
        suite can assert the arithmetic (`live trigram − recorded gap`) equals the count of
        documents holding a gram in every state a catalog can be in, and can prove the
        comparison goes red on a missed reconcile.
        """
        return self._conn.execute(GRAM_COVERED_COUNT_SQL).fetchone()[0]

    def _gram_uncovered_derived(self) -> tuple[list, int]:
        """The derived arm of ADR-0029 — the oracle, not the query path.

        Same return shape and same honesty about a truncated answer as `_gram_uncovered()`.
        The suite asserts the two agree after every mutation it makes, and builds the
        disagreement on purpose to prove the comparison can fail: a gap row wrongly ABSENT
        is a short query that misses a document and says nothing.
        """
        rows = self._conn.execute(
            GRAMS_UNCOVERED_ROWS_SQL, (SHORT_QUERY_SCAN_LIMIT + 1,)
        ).fetchall()
        return list(rows[:SHORT_QUERY_SCAN_LIMIT]), len(rows)

    def _backfill_grams(self) -> None:
        """Build the gram index for documents that predate it (schema v2 -> v3).

        Called from `_migrate`, so it runs on OPEN of an older catalog: the same rule
        the tokenizer column follows — a migration that made the owner re-ingest their
        documents would not be a migration. One pass, unbounded, and a blob that fails
        verification is left uncovered rather than failing the open: the scan still
        answers for it.
        """
        rows, _ = self._live_trigram_rows()
        missing = [r for r in rows if not self._conn.execute(
            "SELECT 1 FROM doc_grams WHERE doc_id = ? LIMIT 1", (r["doc_id"],)
        ).fetchone()]
        with self._conn:
            for row in missing:
                try:
                    body = self._read_verified_blob(
                        row["blob_sha256"], row["archive_rel"]
                    ).decode("utf-8", "replace")
                except CatalogError:
                    continue
                self._grams_insert(row["doc_id"], row["path"], row["title"], body,
                                   "trigram")
            # ADR-0029 call site 3 of 6, and the one that matters most for a migration: a
            # document whose blob failed verification got no grams above and never reached
            # `_grams_insert` — it is exactly the document the exception set exists to name,
            # so it is reconciled here rather than left to look covered.
            for row in rows:
                self._reconcile_gram_gap(row["doc_id"])

    def _unindex(self, doc_id: int, path: str, title: str | None, sha: str, rel: str,
                 tokenizer: str = DEFAULT_TOKENIZER) -> None:
        # The grams need no blob and cannot fail, so they go first: a document that is
        # no longer live must leave the short-query index even when its payload has
        # already gone missing. `_grams_delete` reconciles the gap row (ADR-0029), which is
        # why this path — and `add()` and `delete()`, its only two callers — needs no
        # separate call: the flags those callers set are written BEFORE they get here.
        self._grams_delete(doc_id)
        try:
            body = self._read_verified_blob(sha, rel).decode("utf-8", "replace")
            self._fts_delete(doc_id, path, title, body, tokenizer)
        except (CatalogError, sqlite3.Error):
            # Leave the row: it is exactly what `compact()` counts as a stale posting, and
            # that count is what makes the compaction rebuild the index from live documents.
            pass

    def _blob_path(self, sha: str) -> Path:
        return self.blob_root / sha[:2] / f"{sha}.lxz"

    def _store_blob(self, canonical: bytes, *, codec: str, level: int) -> tuple[str, str]:
        """Write canonical bytes as one `.lxz`, content-addressed. Returns (sha, rel)."""
        sha = hashlib.sha256(canonical).hexdigest()
        existing = self._conn.execute(
            "SELECT archive_rel FROM blobs WHERE sha256 = ?", (sha,)
        ).fetchone()
        if existing:
            return sha, existing["archive_rel"]  # dedupe: identical content stored once

        archive = lxz_pack(canonical, level=level, codec=codec)
        rel = f"{BLOB_DIR}/{sha[:2]}/{sha}.lxz"
        target = self.root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".lxz.tmp")
        tmp.write_bytes(archive)
        os.replace(tmp, target)  # atomic: a reader never sees a partial blob
        return sha, rel

    # -- mutation ----------------------------------------------------------

    def add(
        self,
        path: str,
        canonical: bytes,
        *,
        title: str | None = None,
        metadata: dict | None = None,
        codec: str = codec_registry.DEFAULT_CODEC,
        level: int = 9,
        tokenizer: str = DEFAULT_TOKENIZER,
        canonicalizer_version: str | None = None,
    ) -> Hit:
        """Append a version of `path`. Previous versions are superseded, not removed.

        `tokenizer` is the one the document's language plugin declares (ADR-0024); it
        decides which FTS table the text is indexed into, and is recorded on the row so
        a later rebuild knows without re-reading the plugin. `canonicalizer_version`
        records which plugin's rules produced `canonical` — the row is the only place
        that can hold it, because blobs are deduplicated by SHA-256 and two plugins can
        legitimately produce the same bytes.
        """
        if not isinstance(canonical, bytes):
            raise CatalogError("add() expects canonical bytes, not str")
        self._table_for(tokenizer)  # refuse an unindexable tokenizer before writing
        meta = metadata or {}
        try:
            meta_json = json.dumps(meta, sort_keys=True)
        except TypeError as exc:
            raise CatalogError(f"metadata must be JSON-serialisable: {exc}") from exc

        sha, rel = self._store_blob(canonical, codec=codec, level=level)
        info, _, _ = read_index((self.root / rel).read_bytes())
        stored = (self.root / rel).stat().st_size
        archive_sha = hashlib.sha256((self.root / rel).read_bytes()).hexdigest()

        with self._conn:
            inserted = self._conn.execute(
                "INSERT OR IGNORE INTO blobs"
                "(sha256, archive_rel, archive_sha256, canonical_bytes, stored_bytes,"
                " codec, created_at) VALUES (?,?,?,?,?,?,?)",
                (sha, rel, archive_sha, len(canonical), stored, info.codec_id, _now()),
            )
            # A deduplicated blob is a no-op INSERT (rowcount 0): the same content added
            # twice is one row, so it is one blob in the recorded total too.
            if inserted.rowcount == 1:
                self._bump_blob_totals(1, stored)
            row = self._conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS v FROM documents WHERE path = ?",
                (path,),
            ).fetchone()
            version = row["v"] + 1
            # supersede every live version of this path, and drop its FTS rows so a
            # search can never return text that is no longer current
            old = list(self._conn.execute(
                "SELECT d.doc_id, d.path, d.title, d.blob_sha256, d.tokenizer,"
                " b.archive_rel"
                " FROM documents d JOIN blobs b ON b.sha256 = d.blob_sha256"
                " WHERE d.path = ? AND d.superseded = 0",
                (path,),
            ))
            for row in old:
                self._conn.execute(
                    "UPDATE documents SET superseded = 1 WHERE doc_id = ?", (row["doc_id"],)
                )
                self._unindex(row["doc_id"], row["path"], row["title"],
                              row["blob_sha256"], row["archive_rel"],
                              row["tokenizer"])
            cur = self._conn.execute(
                "INSERT INTO documents"
                "(path, version, blob_sha256, title, metadata, added_at, tokenizer,"
                " canonicalizer_version, canonical_bytes, stored_bytes)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (path, version, sha, title, meta_json, _now(), tokenizer,
                 canonicalizer_version, len(canonical), stored),
            )
            doc_id = int(cur.lastrowid)
            self._fts_insert(doc_id, path, title,
                             canonical.decode("utf-8", "replace"), tokenizer)
            self._grams_insert(doc_id, path, title,
                               canonical.decode("utf-8", "replace"), tokenizer)

        return Hit(
            doc_id=doc_id, path=path, version=version, title=title, metadata=meta,
            canonical_bytes=len(canonical), stored_bytes=stored,
            codec=info.codec_id, blob_sha256=sha,
        )

    def delete(self, path: str) -> int:
        """Tombstone every live version of `path`. Returns rows affected (0 = absent)."""
        with self._conn:
            rows = list(self._conn.execute(
                "SELECT d.doc_id, d.path, d.title, d.blob_sha256, d.tokenizer,"
                " b.archive_rel"
                " FROM documents d JOIN blobs b ON b.sha256 = d.blob_sha256"
                " WHERE d.path = ? AND d.deleted = 0",
                (path,),
            ))
            for row in rows:
                self._conn.execute(
                    "UPDATE documents SET deleted = 1 WHERE doc_id = ?", (row["doc_id"],)
                )
                self._unindex(row["doc_id"], row["path"], row["title"],
                              row["blob_sha256"], row["archive_rel"],
                              row["tokenizer"])
        return len(rows)

    # -- query -------------------------------------------------------------

    def get(self, path_or_id: str | int, *, text: bool = True) -> Hit | None:
        """Fetch one live document by path or doc_id, decoding and verifying it."""
        if isinstance(path_or_id, int):
            row = self._conn.execute(
                "SELECT d.*, b.codec, b.archive_rel"
                " FROM documents d JOIN blobs b ON b.sha256 = d.blob_sha256"
                " WHERE d.doc_id = ? AND d.deleted = 0 AND d.superseded = 0",
                (path_or_id,),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT d.*, b.codec, b.archive_rel"
                " FROM documents d JOIN blobs b ON b.sha256 = d.blob_sha256"
                " WHERE d.path = ? AND d.deleted = 0 AND d.superseded = 0",
                (path_or_id,),
            ).fetchone()
        if row is None:
            return None
        body = None
        if text:
            raw = self._read_verified_blob(row["blob_sha256"], row["archive_rel"])
            body = raw.decode("utf-8", "replace")
        return Hit(
            doc_id=row["doc_id"], path=row["path"], version=row["version"],
            title=row["title"], metadata=json.loads(row["metadata"]),
            canonical_bytes=row["canonical_bytes"], stored_bytes=row["stored_bytes"],
            codec=row["codec"], blob_sha256=row["blob_sha256"], text=body,
        )

    def _read_verified_blob(self, sha: str, rel: str) -> bytes:
        """Decode a blob and check it against the index hash before trusting it."""
        target = self.root / rel
        if not target.exists():
            raise CatalogError(f"blob missing from store: {rel}")
        try:
            payload = lxz_unpack(target.read_bytes())
        except ContainerError as exc:
            raise CatalogError(f"blob {sha[:12]}… failed container verification: {exc}") from exc
        if hashlib.sha256(payload).hexdigest() != sha:
            raise CatalogError(
                f"blob {sha[:12]}… decoded to content with a different SHA-256 — "
                "refusing to return it"
            )
        return payload

    def _fts_rowids(self, query: str) -> list[int]:
        """Rowids matching `query`, degrading gracefully instead of raising.

        FTS5 raises on syntax it does not understand, and users type things like
        `self-attention`, `C++`, `AND`, or an unbalanced quote. Three attempts, in
        order of how much they preserve the user's intent:

        1. the query as given, so real FTS syntax (`a OR b`, `title:x`, `foo*`) works;
        2. the query **reduced to its word tokens, ANDed** — this is what rescues
           `self-attention`, which FTS5 reads as a syntax error rather than as two
           words;
        3. a single quoted token, for a one-word query that FTS5 still objects to.

        A quoted *phrase* is deliberately not an attempt: this index is built with
        `detail=column`, which stores no positions, so a multi-word phrase matches
        nothing at all — a silent zero-result failure, which is worse than an error.
        """
        for candidate in (query, self._and_of_tokens(query), self._single_token(query)):
            if not candidate:
                continue
            found: set[int] = set()
            raised = False
            for table in FTS_TABLES:
                try:
                    found.update(
                        r["rowid"]
                        for r in self._conn.execute(
                            f"SELECT rowid FROM {table} WHERE {table} MATCH ?",
                            (candidate,),
                        )
                    )
                except sqlite3.OperationalError:
                    # One index rejecting the query must not hide the other's answer:
                    # `trigram` refuses anything shorter than three characters, and a
                    # mixed catalog is the normal case now (ADR-0024).
                    raised = True
            if found:
                return sorted(found)
            if not raised:
                # The index understood the query and had no match. That is an answer,
                # so the next candidate (a looser reading of the same text) is not
                # tried — exactly as before.
                break
        # Nothing matched, and the trigram index has now said why it could not help: a
        # query shorter than three characters has no trigram to match. Answer it from
        # the gram index instead of returning the silent zero this fallback exists to
        # remove, and from the documents themselves only for what the index lacks.
        return self._short_query(query)

    def _short_query(self, query: str) -> list[int]:
        """Rowids for a query below `TRIGRAM_FLOOR` — from the gram index, first.

        ADR-0024 named two ways off the trigram floor. The scan was built first
        (2026-11-21) because it needs no re-ingestion and so works on catalogs that
        already exist; this is the second — the bigram pre-segmentation the ADR left
        open — and it is now the path a short query takes. A one- or two-character
        query is a gram lookup, so its cost is the size of the ANSWER rather than the
        size of the corpus, and it cannot be truncated.

        The scan is kept for the two cases an index genuinely cannot answer:

        * a document the gram index does not hold yet — one written by a catalog that
          was never backfilled, or a blob that failed verification;
        * a needle whose *folded* form is longer than two characters (`ß` folds to
          `ss`, `ﬃ` to `ffi`), which no unigram or bigram can represent.

        `last_search_truncated` is about the part that was SCANNED, not about the
        answer: an index hit is complete, so a bounded scan alongside it must not make
        a complete result look partial — the failure this flag exists to prevent is the
        opposite one.
        """
        needle = query.strip()
        if not needle or len(needle) >= TRIGRAM_FLOOR:
            return []
        folded = needle.casefold()
        if len(folded) > SHORT_QUERY_GRAM_MAX:
            return self._short_query_scan(query)
        found = self._gram_rowids(folded)
        missing, total_missing_at_least = self._gram_uncovered()
        if missing:
            found |= set(self._scan_rows(missing, folded))
            self.last_search_truncated = total_missing_at_least > len(missing)
        return sorted(found)

    def _scan_rows(self, rows: list, folded: str) -> list[int]:
        """Rowids among `rows` whose path, title or text contains `folded`.

        The match is **literal**, not FTS syntax: `%` and `_` are characters, not
        wildcards, because this is a substring test in Python rather than a `LIKE`
        pattern built out of user text. A blob that fails verification is skipped, not
        fatal: one damaged document must not turn every short query into an error.
        """
        found: list[int] = []
        for row in rows:
            haystacks = [row["path"] or "", row["title"] or ""]
            try:
                haystacks.append(
                    self._read_verified_blob(row["blob_sha256"], row["archive_rel"])
                    .decode("utf-8", "replace")
                )
            except CatalogError:
                continue
            if any(folded in h.casefold() for h in haystacks):
                found.append(row["doc_id"])
        return found

    def _short_query_scan(self, query: str) -> list[int]:
        """Rowids of live CJK documents whose text contains `query` literally.

        ADR-0024 recorded the trigram floor as open work and named two ways off it: a
        bigram pre-segmentation of the body, or a short-query scan over live documents.
        This is the scan — the one that needs no re-ingestion of anything already
        stored, so it works on catalogs built before it existed.

        What it is and is not:

        * It answers only queries the index genuinely cannot: the needle is the whole
          query, stripped, and nothing shorter than `TRIGRAM_FLOOR` is scanned.
        * It is **literal**, not FTS syntax. `%` and `_` are characters, not wildcards,
          because the match is a substring test in Python rather than a `LIKE` pattern
          built out of user text — a query of `%` finds documents containing `%` and
          nothing else.
        * It is **bounded** in documents (`SHORT_QUERY_SCAN_LIMIT`), and it says when
          the bound bit. A bounded scan that stayed quiet would be the same silent
          partial answer as the zero it replaces.
        * A blob that fails verification is skipped, not fatal: one damaged document
          must not turn every short query into an error.
        """
        needle = query.strip()
        if not needle or len(needle) >= TRIGRAM_FLOOR:
            return []
        rows, total = self._live_trigram_rows(SHORT_QUERY_SCAN_LIMIT)
        self.last_search_truncated = total > len(rows)
        return self._scan_rows(rows, needle.casefold())

    @staticmethod
    def _and_of_tokens(query: str) -> str | None:
        """`self-attention` -> `self AND attention`; None when there are no words."""
        tokens = [t for t in re.split(r"\W+", query, flags=re.UNICODE) if t]
        if len(tokens) < 2:
            return None
        return " AND ".join(f'"{t}"' for t in tokens)

    @staticmethod
    def _single_token(query: str) -> str | None:
        tokens = [t for t in re.split(r"\W+", query, flags=re.UNICODE) if t]
        if len(tokens) != 1:
            return None
        return f'"{tokens[0]}"'

    def search(
        self,
        query: str | None = None,
        *,
        filters: dict | None = None,
        limit: int = 20,
        with_text: bool = False,
    ) -> list[Hit]:
        """Full-text + metadata query over live documents.

        `query` uses FTS5 syntax. A query that FTS5 cannot parse is retried as a
        quoted phrase rather than raising — a user typing `C++` or an unbalanced
        quote should get no results, not a stack trace.

        A query shorter than `TRIGRAM_FLOOR` that no index can answer is answered from
        the per-document gram index (ADR-0024's bigram pre-segmentation), and only for
        documents that index does not hold yet by a bounded literal scan of them.
        Check `last_search_truncated` afterwards: True means the scan hit its document
        bound and the answer is partial.
        """
        self.last_search_truncated = False
        where = ["d.deleted = 0", "d.superseded = 0"]
        params: list = []
        for key, value in (filters or {}).items():
            # ASCII word chars only. `isalnum()` alone accepts Unicode letters,
            # which would put arbitrary codepoints inside a JSON path expression —
            # not exploitable today, but the guard should be as narrow as the job.
            if not re.fullmatch(r"[A-Za-z0-9_]+", key):
                raise CatalogError(f"unsafe filter key: {key!r}")
            where.append(f"json_extract(d.metadata, '$.{key}') = ?")
            params.append(value)

        if query:
            ids = self._fts_rowids(query)
            if not ids:
                return []
            where.append(f"d.doc_id IN ({','.join('?' * len(ids))})")
            params.extend(ids)

        sql = (
            "SELECT d.*, b.codec, b.archive_rel"
            " FROM documents d JOIN blobs b ON b.sha256 = d.blob_sha256"
            f" WHERE {' AND '.join(where)} ORDER BY d.path LIMIT ?"
        )
        params.append(int(limit))
        hits: list[Hit] = []
        for row in self._conn.execute(sql, params):
            body = None
            if with_text:
                raw = self._read_verified_blob(row["blob_sha256"], row["archive_rel"])
                body = raw.decode("utf-8", "replace")
            hits.append(Hit(
                doc_id=row["doc_id"], path=row["path"], version=row["version"],
                title=row["title"], metadata=json.loads(row["metadata"]),
                canonical_bytes=row["canonical_bytes"], stored_bytes=row["stored_bytes"],
                codec=row["codec"], blob_sha256=row["blob_sha256"], text=body,
            ))
        return hits

    # -- maintenance -------------------------------------------------------

    def compact(self, *, dry_run: bool = False, verify: bool = False) -> dict:
        """Remove superseded/deleted rows and orphan blobs. The only lossy operation.

        Reports exactly what it removed, because this is the one call that can destroy
        bytes a user might still want.

        The index rebuild is CONDITIONAL, because it is a repair and not a requirement
        (`benchmarks/results-compact-rebuild.json`): `_unindex` already removes a
        document's FTS rows on the happy path, so compacting a healthy store has nothing
        to repair — while rebuilding anyway decodes every live blob to prove it. The
        rebuild therefore runs only when it is the one thing that can fix something (the
        index still holds a row for a document that is no longer live, which is what the
        blob-already-gone failure path leaves behind) or when the caller asks for it with
        `verify=True` — the same rebuild, used deliberately as a store-integrity check.

        The report says which of the two happened (`index_rebuilt`, `blobs_verified`), so
        a compaction that verified nothing can never be read as one that verified
        everything.
        """
        dead = [
            r["doc_id"]
            for r in self._conn.execute(
                "SELECT doc_id FROM documents WHERE deleted = 1 OR superseded = 1"
            )
        ]
        live_blobs = {
            r["sha256"] for r in self._conn.execute("SELECT sha256 FROM blobs")
        }
        # Only LIVE rows keep a blob alive. Counting dead rows here was a real bug
        # (found by test_compact_reclaims...): every blob still had a referencing
        # tombstone, so nothing was ever orphaned and bytes_freed was always 0.
        referenced = {
            r["blob_sha256"]
            for r in self._conn.execute(
                "SELECT blob_sha256 FROM documents WHERE deleted = 0 AND superseded = 0"
            )
        }
        orphans = sorted(live_blobs - referenced)
        freed = 0
        for sha in orphans:
            rel = self._conn.execute(
                "SELECT archive_rel FROM blobs WHERE sha256 = ?", (sha,)
            ).fetchone()["archive_rel"]
            path = self.root / rel
            if path.exists():
                freed += path.stat().st_size

        if not dry_run:
            with self._conn:
                for doc_id in dead:
                    for table in FTS_TABLES:
                        try:
                            self._conn.execute(
                                f"DELETE FROM {table} WHERE rowid = ?", (doc_id,)
                            )
                        except sqlite3.OperationalError:
                            # Contentless FTS5 refuses DELETE; `_rebuild_index()` below
                            # drops and recreates both tables anyway, so the row is
                            # removed a moment later by the rebuild.
                            pass
                    self._conn.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))
                for sha in orphans:
                    orphan = self._conn.execute(
                        "SELECT stored_bytes FROM blobs WHERE sha256 = ?", (sha,)
                    ).fetchone()
                    self._conn.execute("DELETE FROM blobs WHERE sha256 = ?", (sha,))
                    self._bump_blob_totals(-1, -(orphan["stored_bytes"] if orphan else 0))
            for sha in orphans:
                rel = f"{BLOB_DIR}/{sha[:2]}/{sha}.lxz"
                try:
                    (self.root / rel).unlink()
                except FileNotFoundError:
                    pass
            self._conn.execute("VACUUM")
            stale = self._stale_posting_count()
            rebuilt = stale > 0 or verify
            if rebuilt:
                self._rebuild_index()
        else:
            # A dry run removes nothing, so there is no post-removal index to measure
            # and nothing to repair: None says "not measured", not "zero found".
            stale = None
            rebuilt = False

        return {
            "documents_removed": len(dead),
            "blobs_removed": len(orphans),
            "bytes_freed": freed,
            "dry_run": dry_run,
            "stale_postings": stale,
            "index_rebuilt": rebuilt,
            "blobs_verified": rebuilt,
        }

    def _stale_posting_count(self) -> int:
        """FTS rows whose document is no longer live — the rebuild's only real repair.

        `_unindex` deletes a document's FTS rows itself, so a healthy compaction leaves
        zero. A row survives only when that delete could not run (the blob was already
        gone when `_unindex` tried to read it), and then a rebuild is the only thing that
        removes it.
        """
        live = {
            r["doc_id"] for r in self._conn.execute(
                "SELECT doc_id FROM documents WHERE deleted = 0 AND superseded = 0"
            )
        }
        stale = 0
        for table in FTS_TABLES:
            try:
                # A contentless FTS5 table still answers a rowid scan.
                rows = self._conn.execute(f"SELECT rowid FROM {table}").fetchall()
            except sqlite3.OperationalError:
                continue
            stale += sum(1 for r in rows if r["rowid"] not in live)
        return stale

    def _rebuild_index(self) -> dict:
        """Recreate the FTS table from live documents. The "rebuild" mode.

        Also re-verifies every live blob on the way through, so a compaction that
        succeeds is evidence the store is intact — and a compaction that raises is
        evidence it is not.
        """
        live = list(self._conn.execute(
            "SELECT d.doc_id, d.path, d.title, d.blob_sha256, d.tokenizer,"
            " b.archive_rel"
            " FROM documents d JOIN blobs b ON b.sha256 = d.blob_sha256"
            " WHERE d.deleted = 0 AND d.superseded = 0"
        ))
        bodies = [
            (row["doc_id"], row["path"], row["title"], row["tokenizer"],
             self._read_verified_blob(row["blob_sha256"], row["archive_rel"])
             .decode("utf-8", "replace"))
            for row in live
        ]
        with self._conn:
            # Contentless FTS5 refuses DELETE, so a rebuild is a drop + recreate.
            for table in FTS_TABLES:
                self._conn.execute(f"DROP TABLE IF EXISTS {table}")
            self._conn.execute(FTS_SCHEMA)
            self._conn.execute(FTS_TRIGRAM_SCHEMA)
            # The gram index is deliberately NOT rebuilt here. It is dropped and
            # recreated for the FTS tables only because a contentless FTS5 table cannot
            # be DELETEd from, so its rows are best-effort and a rebuild is the repair.
            # `doc_grams` has neither problem: `_unindex` deletes a document's grams
            # exactly, before it touches the blob, so the table holds only live
            # documents and a rebuild here would be code no input could tell from its
            # own removal (a mutation sweep found exactly that).
            for doc_id, path, title, tokenizer, body in bodies:
                self._fts_insert(doc_id, path, title, body, tokenizer)
        return {"indexed": len(bodies)}

    def stats(self) -> dict:
        """What is in here, and how much the container + index cost."""
        # ONE pass over `documents` answers every count the report needs — the totals, the
        # deleted and superseded flags, the live sums over `blobs`, and which index each live
        # document sits in (ADR-0024). It used to be three walks of the same table (the flag
        # counts 663 VM steps at 65 documents, the live sums 864, the tokenizer histogram
        # 944: 2,471 steps to read one table once), which is what STATS_DOCUMENT_PASS_SQL's
        # GROUP BY replaces. The histogram is built from the live groups only, so a tokenizer
        # that holds nothing live still does not appear in it.
        groups = self._conn.execute(STATS_DOCUMENT_PASS_SQL).fetchall()
        documents = deleted = superseded = 0
        live_n = canonical = stored = 0
        # Which index each live document sits in (ADR-0024). Reported rather than
        # inferred: a catalog that is mostly `trigram` pays for positions on every one
        # of those documents, and the owner should be able to see that in one number.
        by_tokenizer: dict[str, int] = {}
        for group in groups:
            n = group["n"]
            documents += n
            deleted += n if group["deleted"] == 1 else 0
            superseded += n if group["superseded"] == 1 else 0
            if group["deleted"] == 0 and group["superseded"] == 0:
                live_n += n
                canonical += group["canonical"]
                stored += group["stored"]
                by_tokenizer[group["tokenizer"]] = (
                    by_tokenizer.get(group["tokenizer"], 0) + n
                )
        # The blob totals are RECORDED in `meta` and moved by `add()`/`compact()`, not
        # walked here: the walk was 273 VM steps at 65 blobs and grew with the table.
        # `STATS_BLOBS_SQL` stays as the oracle the suite compares the counters against.
        blob_count, _blob_stored = self._blob_totals()
        # The gram index is the other side of the same trade: it is what answers a
        # short query without reading a blob, and it is stored per document, so the
        # owner should be able to see how many documents carry one and how many are
        # still waiting for the backfill.
        gram_rows = self._conn.execute("SELECT COUNT(*) AS n FROM doc_grams").fetchone()["n"]
        gram_uncovered = self._gram_uncovered_count()
        # How many live documents the gram index covers. It used to be
        # `COUNT(DISTINCT doc_id) FROM doc_grams` — a covering scan of every posting row, and
        # the largest number left in this report (6,321 VM steps at 65 documents against 9
        # for `grams` beside it). It is now the arithmetic of two numbers the report already
        # has: the live trigram documents (`by_tokenizer` above) minus the recorded gap.
        # The derived count is kept as `_gram_covered_count_derived()` and compared by the
        # suite after every write path, the way ADR-0029's uncovered set is.
        gram_docs = by_tokenizer.get("trigram", 0) - gram_uncovered
        index_bytes = self.index_path.stat().st_size if self.index_path.exists() else 0
        return {
            "documents": documents,
            "deleted": deleted,
            "superseded": superseded,
            "live_documents": live_n,
            "by_tokenizer": by_tokenizer,
            "gram_index": {
                "documents": gram_docs,
                "grams": gram_rows,
                "uncovered": gram_uncovered,
            },
            "blobs": blob_count,
            "canonical_bytes": canonical,
            "stored_bytes": stored,
            "ratio": (stored / canonical) if canonical else 1.0,
            "index_bytes": index_bytes,
            # The number that decides whether this design is worth it: index overhead
            # is a percentage of the payload, and it is stored uncompressed on purpose.
            "index_overhead_pct": (index_bytes / stored * 100) if stored else 0.0,
            # The same number against uncompressed text — the figure that says whether
            # queryability is cheap (measured ~6 % at detail=column) or not.
            "index_vs_canonical_pct": (index_bytes / canonical * 100) if canonical else 0.0,
        }

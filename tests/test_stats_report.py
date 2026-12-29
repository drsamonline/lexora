"""`stats()` reads `documents` once, not three times — and answers the same report.

The report used to walk the same table three times: the deleted/superseded flag counts
(663 VM steps at 65 documents), the live sums over `blobs` (864) and the tokenizer
histogram (944) — **2,471 steps to read one table once**, and the whole report cost 2,767
at that size. `STATS_DOCUMENT_PASS_SQL` is one grouped pass over `documents` and the whole
report now costs **2,158**.

A cheaper report is only an improvement if it is the SAME report, so these tests are
differential first: the three retired statements are kept here as the oracle and compared
to `stats()` in every state a catalog can be in — empty, live, superseded, deleted, a
document that is both (a superseded version tombstoned by a later `delete()`), and a
tokenizer that holds nothing live. The structural test counts what SQLite was actually
asked, through a trace callback and the planner, not a read of the source: exactly one
statement in the whole report SCANS `documents`. And a mutation drops the deleted flag
from the pass on purpose, because a comparison that cannot fail is decoration.
"""

from __future__ import annotations

import pathlib
import re

import pytest

from lexora import catalog as cat_mod
from lexora.catalog import (
    BLOB_COUNT_META_KEY,
    BLOB_STORED_META_KEY,
    STATS_BLOBS_SQL,
    STATS_DOCUMENT_PASS_SQL,
    Catalog,
)

# The three statements `stats()` ran before the one pass. They are the oracle: the report
# must answer what they answered, in every state, or the change is a regression with a
# smaller number beside it.
RETIRED_FLAG_COUNTS_SQL = (
    "SELECT COUNT(*) AS docs,"
    " SUM(CASE WHEN deleted = 1 THEN 1 ELSE 0 END) AS deleted,"
    " SUM(CASE WHEN superseded = 1 THEN 1 ELSE 0 END) AS superseded"
    " FROM documents"
)
RETIRED_LIVE_SUMS_SQL = (
    "SELECT COUNT(*) AS n, COALESCE(SUM(b.canonical_bytes),0) AS canonical,"
    " COALESCE(SUM(b.stored_bytes),0) AS stored"
    " FROM documents d JOIN blobs b ON b.sha256 = d.blob_sha256"
    " WHERE d.deleted = 0 AND d.superseded = 0"
)
RETIRED_TOKENIZER_HISTOGRAM_SQL = (
    "SELECT tokenizer, COUNT(*) AS n FROM documents"
    " WHERE deleted = 0 AND superseded = 0 GROUP BY tokenizer"
)

REPORTED = (
    "documents",
    "deleted",
    "superseded",
    "live_documents",
    "by_tokenizer",
    "canonical_bytes",
    "stored_bytes",
)


def _oracle(catalog: Catalog) -> dict:
    """The three walks, answered straight from SQLite — the truth the pass is held to."""
    conn = catalog._conn
    flags = conn.execute(RETIRED_FLAG_COUNTS_SQL).fetchone()
    live = conn.execute(RETIRED_LIVE_SUMS_SQL).fetchone()
    histogram = {
        row["tokenizer"]: row["n"]
        for row in conn.execute(RETIRED_TOKENIZER_HISTOGRAM_SQL)
    }
    return {
        "documents": flags["docs"] or 0,
        "deleted": flags["deleted"] or 0,
        "superseded": flags["superseded"] or 0,
        "live_documents": live["n"] or 0,
        "by_tokenizer": histogram,
        "canonical_bytes": live["canonical"] or 0,
        "stored_bytes": live["stored"] or 0,
    }


def _report(catalog: Catalog) -> dict:
    stats = catalog.stats()
    return {key: stats[key] for key in REPORTED}


def _assert_agree(catalog: Catalog, state: str) -> None:
    got, want = _report(catalog), _oracle(catalog)
    assert got == want, (
        f"the one-pass report disagrees with the three walks after {state}:\n"
        f"  report {got}\n  oracle {want}"
    )


def _catalog(tmp_path: pathlib.Path) -> Catalog:
    return Catalog(tmp_path / "db", create=True)


def test_the_report_is_the_three_walks_it_replaced(tmp_path: pathlib.Path) -> None:
    """Every state a catalog can be in, compared to the oracle — not just the happy path.

    The states are the ones a pass over `documents` can get wrong: an EMPTY catalog (no
    group rows at all, so every total must still be a number), a live document, a document
    the trigram index never held, a superseding write (the old version is `superseded=1`),
    a tombstone, a document that is BOTH superseded and deleted (a later `delete()` sets
    `deleted=1` on every version of the path, superseded ones included — the flag counts
    are independent sums, so that document counts in both), and a tokenizer whose only
    documents are dead, which must not appear in the histogram.
    """
    with _catalog(tmp_path) as catalog:
        _assert_agree(catalog, "an empty catalog")

        catalog.add("a.txt", b"alpha beta gamma delta", tokenizer="trigram")
        _assert_agree(catalog, "one live trigram document")

        catalog.add("prose.txt", b"plain ascii prose, one word at a time")
        _assert_agree(catalog, "a live unicode61 document")

        catalog.add("a.txt", b"alpha beta gamma epsilon", tokenizer="trigram")
        _assert_agree(catalog, "superseding a document")

        catalog.delete("a.txt")
        _assert_agree(catalog, "deleting a path whose old version was superseded")

        catalog.add("gone.txt", b"another prose document, soon deleted")
        catalog.delete("gone.txt")
        _assert_agree(catalog, "a tokenizer that holds nothing live any more")

        rows = catalog._conn.execute(
            "SELECT deleted, superseded, COUNT(*) AS n FROM documents"
            " GROUP BY deleted, superseded"
        ).fetchall()
        both = [row for row in rows if row["deleted"] == 1 and row["superseded"] == 1]
        assert both, "the fixture never reached the both-flags state it claims to test"


def test_the_report_scans_documents_once(tmp_path: pathlib.Path) -> None:
    """The structural claim, measured the way SQLite saw it: one SCAN of `documents`.

    A trace callback lists the statements the report actually runs and the planner says
    which of them SCAN `documents` (a `SCAN d` or `SCAN documents` line). Three walks of the
    same table showed up here as three scans; the pass shows up as one, and the recorded
    gap count beside it stays a seek of `doc_gram_gap` (ADR-0029), not a scan. Reading the
    source would pass a copy of the retired SQL pasted back in; this cannot.
    """
    with Catalog(tmp_path / "db", create=True) as catalog:
        catalog.add("a.txt", b"alpha beta gamma delta", tokenizer="trigram")
        catalog.add("b.txt", b"plain ascii prose", tokenizer="unicode61")
        catalog.add("a.txt", b"alpha beta gamma epsilon", tokenizer="trigram")
        catalog.delete("b.txt")

        statements: list[str] = []
        catalog._conn.set_trace_callback(statements.append)
        try:
            report = catalog.stats()
        finally:
            catalog._conn.set_trace_callback(None)

        assert report["live_documents"] == 1
        selects = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
        scans = []
        for statement in selects:
            plan = [
                row["detail"]
                for row in catalog._conn.execute("EXPLAIN QUERY PLAN " + statement)
            ]
            if any(re.match(r"SCAN (documents|d)\b", detail) for detail in plan):
                scans.append((statement, plan))

    assert len(scans) == 1, (
        f"the report SCANS `documents` {len(scans)} times, not once:"
        f" {[plan for _, plan in scans]}"
    )
    scanned, plan = scans[0]
    assert scanned.strip() == STATS_DOCUMENT_PASS_SQL, (
        "the one scan of `documents` is not the shipped pass — a copy of the retired"
        " statement is back in the report"
    )
    assert "GROUP BY" in scanned.upper(), (
        "the pass is not grouped: the flag counts, the histogram and the sums cannot all"
        " come out of one ungrouped scan"
    )
    assert not any("JOIN" in detail for detail in plan), (
        f"the pass joins `blobs` again: {plan} — the byte sums come off the document row"
        " now (schema v5); the join was 788 of the pass's 1,862 VM steps at 65 documents"
    )


def test_the_one_pass_costs_less_than_the_three_walks_it_replaced(
    tmp_path: pathlib.Path,
) -> None:
    """The measurement the row asked for, on the 65-document shape ADR-0029 quotes.

    VM steps with a progress handler at granularity 1, the way the gram-gap cost tests
    measure. The relations, not the numbers, are asserted: one pass costs less than the
    three walks summed, and the WHOLE report at 65 documents costs less than the three
    walks did — the old report was 2,767 steps against 2,471 for the three statements, so
    the second assertion is the one the three-walk code cannot pass.
    """

    def cost(catalog: Catalog, fn) -> int:
        ticks = [0]

        def tick() -> int:
            ticks[0] += 1
            return 0

        catalog._conn.set_progress_handler(tick, 1)
        try:
            fn()
        finally:
            catalog._conn.set_progress_handler(None, 0)
        return ticks[0]

    with Catalog(tmp_path / "db", create=True) as catalog:
        for n in range(1, 66):
            catalog.add(f"doc{n:03d}.txt", f"第{n}份文档 内容".encode(), tokenizer="trigram")
            if n == 65:
                conn = catalog._conn
                walks = (
                    cost(
                        catalog,
                        lambda conn=conn: conn.execute(RETIRED_FLAG_COUNTS_SQL).fetchone(),
                    )
                    + cost(
                        catalog,
                        lambda conn=conn: conn.execute(RETIRED_LIVE_SUMS_SQL).fetchone(),
                    )
                    + cost(
                        catalog,
                        lambda conn=conn: conn.execute(
                            RETIRED_TOKENIZER_HISTOGRAM_SQL
                        ).fetchall(),
                    )
                )
                one_pass = cost(
                    catalog,
                    lambda conn=conn: conn.execute(STATS_DOCUMENT_PASS_SQL).fetchall(),
                )
                whole = cost(catalog, catalog.stats)
                assert _report(catalog) == _oracle(catalog)

    assert one_pass < walks, (
        f"the one pass ({one_pass} steps) is not cheaper than the three walks it replaced"
        f" ({walks} steps)"
    )
    assert whole < walks, (
        f"the whole report still costs more at 65 documents ({whole} steps) than the three"
        f" walks did ({walks}) — the walks are back, or something new pays for them"
    )


def test_a_pass_that_drops_the_deleted_flag_goes_red(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove the comparison can fail: a pass that forgets `deleted` reports a wrong catalog.

    `deleted` is the flag a one-pass grouping is most likely to lose — with it dropped from
    the key, a deleted document merges into a live group, so the live totals include it and
    the histogram lists a tokenizer that holds nothing live. The mutated statement is the
    shipped one with that single change, and the differential assertion is the one that
    goes red; the counts are asserted wrong by name so the failure is the expected one.
    """
    mutant = STATS_DOCUMENT_PASS_SQL.replace("d.deleted AS deleted", "0 AS deleted")
    assert mutant != STATS_DOCUMENT_PASS_SQL, "the mutation changed nothing"

    with _catalog(tmp_path) as catalog:
        catalog.add("live.txt", b"alpha beta gamma delta", tokenizer="trigram")
        catalog.add("gone.txt", b"another prose document, soon deleted")
        catalog.delete("gone.txt")
        assert _report(catalog) == _oracle(catalog), "the unmutated pass disagrees"

        monkeypatch.setattr(cat_mod, "STATS_DOCUMENT_PASS_SQL", mutant)
        report, oracle = _report(catalog), _oracle(catalog)

    assert report["deleted"] == 0 and oracle["deleted"] == 1, (
        "the mutant did not lose the deleted flag the way this test is about"
    )
    assert report["live_documents"] == 2 and oracle["live_documents"] == 1, (
        "the deleted document was counted live — the comparison that should have caught it"
        " stayed green"
    )
    assert "unicode61" in report["by_tokenizer"], (
        "the dead tokenizer is in the histogram of the mutant — the histogram guard is"
        " decoration"
    )
    assert "unicode61" not in oracle["by_tokenizer"]
    assert report != oracle, "the differential assertion would not have gone red"


# ---------------------------------------------------------------------------------------
# The `blobs` aggregate — the last walk left in the report, and the covering index that
# was measured and NOT taken (2026-12-26).
#
# `stats()` reads two numbers off the whole `blobs` table (`COUNT(*)` and
# `SUM(stored_bytes)`), dead documents included. They cannot come out of the one pass over
# `documents`: a blob whose every document is dead is still in `blobs`, and only
# `compact()` removes it. So it is a walk — 273 VM steps at 65 blobs, ~4.2 a row, growing
# with the table. The row's question was whether a covering index on `blobs(stored_bytes)`
# makes that an index-only scan cheaper than the table walk, and what it costs the write.
#
# The answer, measured below on the 65-document shape: it does not. The plan does become
# `SCAN blobs USING COVERING INDEX blobs_stored`, and the VM steps are the SAME (273 with
# and without it — an index scan still visits every row), while every `INSERT INTO blobs`
# costs 5 more VM steps (32 -> 37) and the index takes a page of its own (4,096 B at 65
# blobs against the table's 24,576 B). No index is added; this test holds the measurement
# and goes red if the covering index is put in the schema.
# ---------------------------------------------------------------------------------------

BLOBS_INDEX_SQL = "CREATE INDEX blobs_stored ON blobs(stored_bytes)"
BLOBS_INSERT_SQL = (
    "INSERT OR IGNORE INTO blobs"
    "(sha256, archive_rel, archive_sha256, canonical_bytes, stored_bytes, codec, created_at)"
    " VALUES (?,?,?,?,?,?,?)"
)


def _steps(conn, fn) -> int:
    """SQLite's own work for one call: a progress handler at granularity 1, as everywhere."""
    ticks = [0]

    def tick() -> int:
        ticks[0] += 1
        return 0

    conn.set_progress_handler(tick, 1)
    try:
        fn()
    finally:
        conn.set_progress_handler(None, 0)
    return ticks[0]


def test_the_blobs_total_counts_a_blob_whose_documents_are_all_dead(
    tmp_path: pathlib.Path,
) -> None:
    """Why the aggregate cannot be folded into the one pass over `documents`.

    `stored_bytes` in the report is the LIVE total and comes from the pass; `blobs` is the
    whole table, so a tombstoned document's blob is still counted until `compact()` removes
    it. A report that counted blobs from the live rows would read 0 here — the differential
    the pass cannot answer, which is what makes the aggregate a walk of its own.
    """
    with _catalog(tmp_path) as catalog:
        catalog.add("gone.txt", b"a prose document, soon deleted")
        catalog.delete("gone.txt")
        stats = catalog.stats()
        assert stats["live_documents"] == 0
        assert stats["blobs"] == 1, (
            "a blob whose only document is dead is still in `blobs` — the live-only count"
            " is what the one pass answers, and it is not this number"
        )
        assert stats["stored_bytes"] == 0, "the live byte sum comes from the pass, not blobs"

        catalog.compact()
        assert catalog.stats()["blobs"] == 0, (
            "compaction is the only thing that removes an orphan blob; it did not"
        )


def test_the_blobs_aggregate_is_a_table_walk_and_a_covering_index_does_not_pay(
    tmp_path: pathlib.Path,
) -> None:
    """The measurement the row asked for, on the 65-document shape ADR-0029 quotes.

    Three facts, all measured rather than read off the source: the shipped plan for the
    aggregate is a scan of the `blobs` table with no covering index in the schema; adding
    `blobs_stored(stored_bytes)` changes the plan to a covering-index scan and does NOT
    lower the VM steps; and the index is not free — every `INSERT INTO blobs` pays more
    steps and the index takes pages of its own. An index that saves no steps and costs the
    write is not taken.
    """
    with Catalog(tmp_path / "db", create=True) as catalog:
        for n in range(1, 66):
            catalog.add(f"doc{n:03d}.txt", f"第{n}份文档 内容".encode(), tokenizer="trigram")
        conn = catalog._conn

        plan = [row["detail"] for row in conn.execute("EXPLAIN QUERY PLAN " + STATS_BLOBS_SQL)]
        assert any(detail.startswith("SCAN blobs") for detail in plan), plan
        assert not any("COVERING INDEX" in detail for detail in plan), (
            f"a covering index on `blobs` is in the schema: {plan} — it was measured not to"
            " pay (same VM steps, more on every insert); re-measure before keeping it"
        )

        walk = _steps(conn, lambda: conn.execute(STATS_BLOBS_SQL).fetchone())

        row = ("f" * 64, "blobs/ff.lxz", "e" * 64, 10, 20, "zstd", "2026-12-26T00:00:00Z")
        insert_before = _steps(conn, lambda: conn.execute(BLOBS_INSERT_SQL, row))
        conn.rollback()

        conn.execute(BLOBS_INDEX_SQL)
        conn.commit()
        indexed_plan = [
            row_["detail"] for row_ in conn.execute("EXPLAIN QUERY PLAN " + STATS_BLOBS_SQL)
        ]
        assert any("COVERING INDEX blobs_stored" in detail for detail in indexed_plan), (
            f"the index did not turn the aggregate into a covering-index scan: {indexed_plan}"
        )

        covered = _steps(conn, lambda: conn.execute(STATS_BLOBS_SQL).fetchone())
        insert_after = _steps(conn, lambda: conn.execute(BLOBS_INSERT_SQL, row))
        conn.rollback()

        index_pages = conn.execute(
            "SELECT COALESCE(SUM(pgsize), 0) FROM dbstat WHERE name = 'blobs_stored'"
        ).fetchone()[0]

    assert covered >= walk, (
        f"the covering index made the aggregate cheaper after all: {walk} VM steps without"
        f" it, {covered} with it — re-measure, and take the index if it holds"
    )
    assert insert_after > insert_before, (
        f"the index did not cost the write: {insert_before} VM steps for an INSERT INTO"
        f" blobs without it, {insert_after} with it"
    )
    assert index_pages > 0, "the covering index is taking no pages — nothing was measured"


# ---------------------------------------------------------------------------------------
# The recorded blob totals — the walk of `blobs` replaced by two counters in `meta`
# (2026-12-27).
#
# `stats()` used to walk `blobs` on every call for `COUNT(*)` and `SUM(stored_bytes)` —
# 273 VM steps at 65 blobs, ~4.2 a row, growing with the table. The counters
# (`blob_count`, `blob_stored_bytes`) sit beside `schema_version` in `meta` and move in
# the same transaction as the row they describe: `add()` inserts a blob (only when the
# INSERT is not the dedupe no-op) and `compact()` deletes the orphans; an older catalog
# is backfilled from the walk on open. `STATS_BLOBS_SQL` is kept as the ORACLE, the way
# ADR-0029 holds the recorded gram gap to the corpus: the counters are compared against
# the walk after every write path, and a mutation that stops moving them turns the
# comparison red.
# ---------------------------------------------------------------------------------------

BLOB_TOTALS_READ_SQL = (
    "SELECT key, value FROM meta WHERE key IN ('blob_count', 'blob_stored_bytes')"
)


def _blob_walk(catalog: Catalog) -> tuple[int, int]:
    """The truth: the walk `stats()` used to run, answered straight from SQLite."""
    row = catalog._conn.execute(STATS_BLOBS_SQL).fetchone()
    return int(row["n"] or 0), int(row["stored"] or 0)


def _blob_recorded(catalog: Catalog) -> tuple[int, int]:
    return catalog._blob_totals()


def test_the_recorded_blob_totals_agree_with_the_walk_after_every_write_path(
    tmp_path: pathlib.Path,
) -> None:
    """Differential first: every state, the counters answer what the walk answers.

    Empty, one live document, a deduplicated add (same bytes under a second path — one
    row, so one blob in the total), a superseding write (the old blob is still in
    `blobs`), a tombstone (the blob stays until `compact()`), `compact()` removing the
    orphans, and a reopen that reads the counters back from disk.
    """
    with _catalog(tmp_path) as catalog:
        assert _blob_recorded(catalog) == _blob_walk(catalog) == (0, 0)

        catalog.add("a.txt", b"alpha beta gamma delta", tokenizer="trigram")
        assert _blob_recorded(catalog) == _blob_walk(catalog)
        assert _blob_recorded(catalog)[0] == 1
        assert catalog.stats()["blobs"] == _blob_walk(catalog)[0]

        # The same content under another path: one blob row, one blob in the counter.
        catalog.add("copy.txt", b"alpha beta gamma delta", tokenizer="trigram")
        assert _blob_recorded(catalog) == _blob_walk(catalog)
        assert _blob_recorded(catalog)[0] == 1, (
            "a deduplicated add (INSERT OR IGNORE, rowcount 0) moved the blob counter"
        )

        catalog.add("a.txt", b"alpha beta gamma epsilon", tokenizer="trigram")
        assert _blob_recorded(catalog) == _blob_walk(catalog)
        assert _blob_recorded(catalog)[0] == 2

        catalog.delete("a.txt")
        assert _blob_recorded(catalog) == _blob_walk(catalog)
        assert _blob_recorded(catalog)[0] == 2, (
            "a tombstoned document's blob is still in `blobs` until `compact()`"
        )

        catalog.compact()
        assert _blob_recorded(catalog) == _blob_walk(catalog)
        assert catalog.stats()["blobs"] == _blob_walk(catalog)[0]

    # Reopened from disk, the counters are the ones that were written.
    with Catalog(tmp_path / "db", create=False) as reopened:
        assert _blob_recorded(reopened) == _blob_walk(reopened)


def test_an_older_catalog_gets_its_blob_totals_backfilled_on_open(
    tmp_path: pathlib.Path,
) -> None:
    """A catalog written before the counters existed is seeded on open, not re-ingested."""
    with _catalog(tmp_path) as catalog:
        catalog.add("a.txt", b"alpha beta gamma delta", tokenizer="trigram")
        catalog.add("b.txt", b"plain ascii prose, one word at a time")
        catalog.delete("a.txt")
        want = _blob_walk(catalog)
        catalog._conn.execute(
            "DELETE FROM meta WHERE key IN (?, ?)",
            (BLOB_COUNT_META_KEY, BLOB_STORED_META_KEY),
        )
        catalog._conn.commit()

    with Catalog(tmp_path / "db", create=False) as reopened:
        assert _blob_recorded(reopened) == want, (
            "opening an older catalog did not backfill the blob totals from the walk"
        )
        reopened.add("c.txt", b"another prose document")
        assert _blob_recorded(reopened) == _blob_walk(reopened)
        reopened.compact()
        assert _blob_recorded(reopened) == _blob_walk(reopened)


def test_the_report_no_longer_walks_blobs_and_the_recorded_read_is_cheaper(
    tmp_path: pathlib.Path,
) -> None:
    """The structural claim, measured: `stats()` runs no statement that SCANS `blobs`."""
    with Catalog(tmp_path / "db", create=True) as catalog:
        for n in range(1, 66):
            catalog.add(f"doc{n:03d}.txt", f"第{n}份文档 内容".encode(), tokenizer="trigram")
        conn = catalog._conn
        statements: list[str] = []
        conn.set_trace_callback(statements.append)
        try:
            report = catalog.stats()
        finally:
            conn.set_trace_callback(None)

        selects = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
        walks = []
        for statement in selects:
            plan = [
                row["detail"] for row in conn.execute("EXPLAIN QUERY PLAN " + statement)
            ]
            if any(re.match(r"SCAN (blobs|b)\b", detail) for detail in plan):
                walks.append((statement, plan))

        assert report["blobs"] == _blob_walk(catalog)[0]
        walk_steps = _steps(conn, lambda: conn.execute(STATS_BLOBS_SQL).fetchone())
        recorded_steps = _steps(
            conn, lambda: conn.execute(BLOB_TOTALS_READ_SQL).fetchall()
        )

    assert not walks, (
        f"the report SCANS `blobs` again: {[plan for _, plan in walks]} — the recorded"
        " totals replaced that walk"
    )
    assert STATS_BLOBS_SQL not in [s.strip() for s in selects], (
        "the report still runs STATS_BLOBS_SQL — it is the oracle now, not the answer"
    )
    assert recorded_steps < walk_steps, (
        f"the recorded read ({recorded_steps} VM steps) is not cheaper than the walk"
        f" ({walk_steps}) — nothing was saved"
    )


def test_a_counter_not_moved_by_add_goes_red(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The mutation: an `add()` that inserts the blob but does not move the counter."""
    with _catalog(tmp_path) as catalog:
        assert _blob_recorded(catalog) == _blob_walk(catalog)
        monkeypatch.setattr(Catalog, "_bump_blob_totals", lambda self, b, s: None)
        catalog.add("x.txt", b"alpha beta gamma delta", tokenizer="trigram")
        recorded, walked = _blob_recorded(catalog), _blob_walk(catalog)

    assert walked[0] == 1 and recorded[0] == 0, (
        "the mutant did not leave the counter where this test is about"
    )
    assert recorded != walked, "the differential assertion would not have gone red"


def test_a_counter_not_moved_by_compact_goes_red(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The mutation: a `compact()` that deletes the orphan but does not move the counter."""
    with _catalog(tmp_path) as catalog:
        catalog.add("gone.txt", b"a prose document, soon deleted")
        catalog.delete("gone.txt")
        monkeypatch.setattr(Catalog, "_bump_blob_totals", lambda self, b, s: None)
        catalog.compact()
        recorded, walked = _blob_recorded(catalog), _blob_walk(catalog)

    assert walked[0] == 0 and recorded[0] == 1, (
        "the mutant did not leave the counter where this test is about"
    )
    assert recorded != walked, "the differential assertion would not have gone red"


# ---------------------------------------------------------------------------------------
# The byte sums come off the DOCUMENT row, not a LEFT JOIN to `blobs` (schema v5,
# 2026-12-28).
#
# The one pass joined `blobs` once per document row for the two byte sums. Measured at 65
# documents: the pass was 1,862 VM steps, and the same grouped pass with the join removed
# and the sums taken from `documents` is 1,470 — the join was 788 of it (a pass with no
# sums at all was 1,074). So `documents` now carries `canonical_bytes` and `stored_bytes`,
# copied from the blob at insert: +4 VM steps on `add()` (1,239 -> 1,243), no extra pages
# on insert, and the whole `stats()` report goes 1,925 -> 1,533.
#
# A carried copy is only an improvement if it is the SAME number the blob holds, so the
# tests below are differential: the joined statement is kept here as the oracle and the
# report is compared to it after every write path. An older catalog is backfilled on open.
# ---------------------------------------------------------------------------------------

RETIRED_JOIN_PASS_SQL = (
    "SELECT d.tokenizer AS tokenizer, d.deleted AS deleted, d.superseded AS superseded,"
    " COUNT(*) AS n,"
    " COALESCE(SUM(b.canonical_bytes), 0) AS canonical,"
    " COALESCE(SUM(b.stored_bytes), 0) AS stored"
    " FROM documents d LEFT JOIN blobs b ON b.sha256 = d.blob_sha256"
    " GROUP BY d.tokenizer, d.deleted, d.superseded"
)


def _joined_pass(catalog: Catalog) -> dict:
    """The pass as it ran with the LEFT JOIN — the oracle for the carried bytes."""
    return {
        row["tokenizer"] + f"/{row['deleted']}/{row['superseded']}": (
            row["n"], row["canonical"], row["stored"]
        )
        for row in catalog._conn.execute(RETIRED_JOIN_PASS_SQL)
    }


def _carried_pass(catalog: Catalog) -> dict:
    return {
        row["tokenizer"] + f"/{row['deleted']}/{row['superseded']}": (
            row["n"], row["canonical"], row["stored"]
        )
        for row in catalog._conn.execute(STATS_DOCUMENT_PASS_SQL)
    }


def test_the_carried_bytes_answer_what_the_join_answered_after_every_write_path(
    tmp_path: pathlib.Path,
) -> None:
    """Differential first: the document row's bytes equal the blob's after every write."""
    with _catalog(tmp_path) as catalog:
        assert _carried_pass(catalog) == _joined_pass(catalog) == {}

        catalog.add("a.txt", b"alpha beta gamma delta", tokenizer="trigram")
        assert _carried_pass(catalog) == _joined_pass(catalog)

        # A deduplicated add: same bytes under another path, one blob row, two documents.
        catalog.add("copy.txt", b"alpha beta gamma delta", tokenizer="trigram")
        assert _carried_pass(catalog) == _joined_pass(catalog)

        # A superseding write: the old version stays, carrying the OLD blob's bytes.
        catalog.add("a.txt", b"alpha beta gamma epsilon", tokenizer="trigram")
        assert _carried_pass(catalog) == _joined_pass(catalog)

        catalog.add("prose.txt", b"plain ascii prose, one word at a time")
        catalog.delete("prose.txt")
        assert _carried_pass(catalog) == _joined_pass(catalog)

        catalog.compact()
        assert _carried_pass(catalog) == _joined_pass(catalog)
        assert _report(catalog) == _oracle(catalog)

    with Catalog(tmp_path / "db", create=False) as reopened:
        assert _carried_pass(reopened) == _joined_pass(reopened)


def test_the_report_is_cheaper_than_the_join_it_replaced(tmp_path: pathlib.Path) -> None:
    """The measurement the row asked for: the join was the cost, and the copy is cheaper.

    On the 65-document shape ADR-0029 quotes. The relations, not the absolute numbers, are
    asserted: the shipped pass costs less than the joined pass it replaced, and the WHOLE
    report now costs less than that one joined statement did.
    """
    with Catalog(tmp_path / "db", create=True) as catalog:
        for n in range(1, 66):
            catalog.add(f"doc{n:03d}.txt", f"第{n}份文档 内容".encode(), tokenizer="trigram")
        conn = catalog._conn
        joined = _steps(conn, lambda: conn.execute(RETIRED_JOIN_PASS_SQL).fetchall())
        shipped = _steps(conn, lambda: conn.execute(STATS_DOCUMENT_PASS_SQL).fetchall())
        whole = _steps(conn, catalog.stats)
        plan = [row["detail"] for row in conn.execute("EXPLAIN QUERY PLAN " + STATS_DOCUMENT_PASS_SQL)]

    assert not any("JOIN" in detail for detail in plan), (
        f"the shipped pass joins `blobs` again: {plan}"
    )
    assert shipped < joined, (
        f"the carried-bytes pass ({shipped} VM steps) is not cheaper than the joined pass"
        f" it replaced ({joined}) — the join was the cost"
    )
    assert whole < joined, (
        f"the whole report ({whole} VM steps) still costs more than the single joined pass"
        f" did ({joined})"
    )


def test_a_v4_catalog_gets_its_document_bytes_backfilled_on_open(
    tmp_path: pathlib.Path,
) -> None:
    """A v4 catalog has no byte columns: opening it adds them, from the blob, not a re-ingest."""
    with _catalog(tmp_path) as catalog:
        catalog.add("a.txt", b"alpha beta gamma delta", tokenizer="trigram")
        catalog.add("b.txt", b"plain ascii prose, one word at a time")
        catalog.add("a.txt", b"alpha beta gamma epsilon", tokenizer="trigram")
        catalog.delete("b.txt")
        want = _joined_pass(catalog)
        conn = catalog._conn
        # Back to the v4 shape: the documents table without the two carried columns.
        conn.execute("ALTER TABLE documents RENAME TO documents_v4")
        conn.execute(
            "CREATE TABLE documents ("
            " doc_id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL,"
            " version INTEGER NOT NULL, deleted INTEGER NOT NULL DEFAULT 0,"
            " superseded INTEGER NOT NULL DEFAULT 0,"
            " blob_sha256 TEXT NOT NULL REFERENCES blobs(sha256), title TEXT,"
            " metadata TEXT NOT NULL DEFAULT '{}', added_at TEXT NOT NULL,"
            " tokenizer TEXT NOT NULL DEFAULT 'unicode61',"
            " canonicalizer_version TEXT, UNIQUE(path, version))"
        )
        conn.execute(
            "INSERT INTO documents SELECT doc_id, path, version, deleted, superseded,"
            " blob_sha256, title, metadata, added_at, tokenizer, canonicalizer_version"
            " FROM documents_v4"
        )
        conn.execute("DROP TABLE documents_v4")
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '4')")
        conn.commit()
        rows_before = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        blobs_before = conn.execute("SELECT COUNT(*) FROM blobs").fetchone()[0]

    with Catalog(tmp_path / "db", create=False) as reopened:
        conn = reopened._conn
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(documents)")}
        assert {"canonical_bytes", "stored_bytes"} <= columns, (
            "opening a v4 catalog did not add the carried byte columns"
        )
        assert conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == rows_before
        assert conn.execute("SELECT COUNT(*) FROM blobs").fetchone()[0] == blobs_before
        assert _carried_pass(reopened) == want == _joined_pass(reopened), (
            "the backfill did not copy the blob's bytes onto the document rows"
        )
        assert _report(reopened) == _oracle(reopened)
        assert conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()["value"] == "5"
        # And a write after the migration still carries the right bytes.
        reopened.add("c.txt", b"another prose document, added after the migration")
        assert _carried_pass(reopened) == _joined_pass(reopened)


def test_a_document_row_that_does_not_carry_its_blobs_bytes_goes_red(
    tmp_path: pathlib.Path,
) -> None:
    """The mutation: one row whose carried bytes are zero, the way a missed copy would leave it."""
    with _catalog(tmp_path) as catalog:
        catalog.add("a.txt", b"alpha beta gamma delta", tokenizer="trigram")
        assert _carried_pass(catalog) == _joined_pass(catalog)
        catalog._conn.execute("UPDATE documents SET canonical_bytes = 0, stored_bytes = 0")
        catalog._conn.commit()
        carried, joined = _carried_pass(catalog), _joined_pass(catalog)

    assert joined and all(entry[1] > 0 for entry in joined.values()), (
        "the fixture has no bytes to lose — the mutation is decoration"
    )
    assert carried != joined, "the differential assertion would not have gone red"
    assert all(entry[1] == 0 for entry in carried.values())


# ---------------------------------------------------------------------------------------
# Measured and NOT taken: a recorded per-(tokenizer, deleted, superseded) aggregate table
# (2026-12-29).
#
# The grouped pass over `documents` is the last walk left in the report — 1,470 of the
# report's 1,533 VM steps at 65 documents. The one cheaper read left is a recorded
# aggregate: one row per (tokenizer, deleted, superseded) group with its count and its two
# byte sums, moved on every write the way the blob totals in `meta` are. Measured on the
# same 65-document shape: reading such a table costs 14 VM steps (38 with four groups)
# against the pass's 1,470 — but every write pays for it: 47 VM steps for the upsert an
# `add()` would do, 37 for the move a supersede or a delete would do (84 for either), and
# a 1,497-step backfill on the first open of an older catalog. That is ~31 writes per
# `stats()` call before the aggregate breaks even, and `stats()` is a report the CLI runs
# once per verb (`lexora db init`, `lexora db stats` — two call sites, none in the GUI).
# It does not pay, so no such table is added; this test holds the measurement and goes
# red if one is put in the schema.
# ---------------------------------------------------------------------------------------

DOC_AGGREGATE_SCHEMA = (
    "CREATE TABLE doc_aggregates ("
    " tokenizer TEXT NOT NULL, deleted INTEGER NOT NULL, superseded INTEGER NOT NULL,"
    " n INTEGER NOT NULL, canonical INTEGER NOT NULL, stored INTEGER NOT NULL,"
    " PRIMARY KEY (tokenizer, deleted, superseded))"
)
DOC_AGGREGATE_BACKFILL = (
    "INSERT INTO doc_aggregates"
    " SELECT tokenizer, deleted, superseded, COUNT(*),"
    " COALESCE(SUM(canonical_bytes), 0), COALESCE(SUM(stored_bytes), 0)"
    " FROM documents GROUP BY tokenizer, deleted, superseded"
)
DOC_AGGREGATE_READ = (
    "SELECT tokenizer, deleted, superseded, n, canonical, stored FROM doc_aggregates"
)
DOC_AGGREGATE_UPSERT = (
    "INSERT INTO doc_aggregates(tokenizer, deleted, superseded, n, canonical, stored)"
    " VALUES (?,?,?,?,?,?)"
    " ON CONFLICT(tokenizer, deleted, superseded) DO UPDATE SET"
    " n = n + excluded.n, canonical = canonical + excluded.canonical,"
    " stored = stored + excluded.stored"
)
DOC_AGGREGATE_MOVE = (
    "UPDATE doc_aggregates SET n = n + ?, canonical = canonical + ?, stored = stored + ?"
    " WHERE tokenizer = ? AND deleted = ? AND superseded = ?"
)


def test_a_recorded_document_aggregate_would_not_pay_and_is_not_in_the_schema(
    tmp_path: pathlib.Path,
) -> None:
    """The measurement the row asked for: would a recorded group aggregate beat the pass?

    The READ side says yes by a wide margin — that is measured here, not assumed. The
    WRITE side is what decides it: an aggregate that has to move on every add, supersede
    and delete pays 47–84 VM steps per write, so it only breaks even after ~31 writes per
    `stats()` call, and `stats()` is one report per CLI verb. Not taken.
    """
    with Catalog(tmp_path / "db", create=True) as catalog:
        for n in range(1, 66):
            catalog.add(f"doc{n:03d}.txt", f"第{n}份文档 内容".encode(), tokenizer="trigram")
        conn = catalog._conn

        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert "doc_aggregates" not in tables, (
            "a recorded document aggregate is in the schema — it was measured not to pay"
            " (47-84 VM steps on every write against 1,456 saved per stats() call, ~31"
            " writes to break even); re-measure before keeping it"
        )

        pass_steps = _steps(conn, lambda: conn.execute(STATS_DOCUMENT_PASS_SQL).fetchall())

        conn.execute(DOC_AGGREGATE_SCHEMA)
        backfill = _steps(conn, lambda: conn.execute(DOC_AGGREGATE_BACKFILL))
        conn.commit()
        read = _steps(conn, lambda: conn.execute(DOC_AGGREGATE_READ).fetchall())
        assert read < pass_steps, (
            f"the recorded aggregate read ({read} VM steps) is not cheaper than the pass"
            f" ({pass_steps}) — then the question is settled by the read alone"
        )

        # Warm the two write statements, then measure one execution of each.
        for _ in range(3):
            conn.execute(DOC_AGGREGATE_UPSERT, ("trigram", 0, 0, 1, 10, 5))
            conn.execute(DOC_AGGREGATE_MOVE, (-1, -10, -5, "trigram", 0, 0))
        upsert = _steps(
            conn, lambda: conn.execute(DOC_AGGREGATE_UPSERT, ("trigram", 0, 0, 1, 10, 5))
        )
        move = _steps(
            conn, lambda: conn.execute(DOC_AGGREGATE_MOVE, (-1, -10, -5, "trigram", 0, 0))
        )
        conn.rollback()

    saving = pass_steps - read
    assert upsert > 0 and move > 0, "the write side measured zero — nothing was measured"
    break_even = saving / upsert
    assert break_even > 20, (
        f"the recorded aggregate now breaks even after {break_even:.1f} writes per"
        f" stats() call ({saving} VM steps saved, {upsert} paid per add, {move} per"
        " supersede/delete) — re-measure the callers before dismissing it"
    )
    assert backfill > pass_steps, (
        "the one-time backfill of an older catalog is not even a pass — the fixture is"
        " not the shape the measurement describes"
    )

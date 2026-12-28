"""Schema v4 — the recorded exception set, held to the truth it is a copy of (ADR-0029).

`doc_gram_gap` exists so a short query stops paying for the corpus: 15.23 SQLite VM steps per
live document on every query, against 16 steps flat for a seek of an empty set. What it buys
is only worth having if the set is TRUE, and the failure is asymmetric — a row wrongly present
costs a scan, a row wrongly ABSENT makes a one- or two-character search miss a document and
say nothing.

So these tests are differential, not happy-path: after every write path the catalog has, the
recorded set must equal the walk that used to answer, which is kept as `_gram_uncovered_derived()`.
The mutation test at the bottom builds the disagreement on purpose, because a comparison that
cannot fail is decoration.
"""

from __future__ import annotations

import pathlib
import sqlite3

import pytest

from lexora.catalog import (
    GRAMS_DELETE_SQL,
    SCHEMA_VERSION,
    Catalog,
)

TRIGRAM_DOCS = (
    ("a.txt", "今天天气很好"),
    ("b.txt", "我们一起去"),
    ("c.txt", "公园散步"),
)


def _ids(rows) -> list[int]:
    return [row["doc_id"] for row in rows]


def _assert_agree(catalog: Catalog, state: str) -> None:
    """The recorded read and the derived walk must answer the same thing. Always."""
    recorded, recorded_total = catalog._gram_uncovered()
    derived, derived_total = catalog._gram_uncovered_derived()
    assert _ids(recorded) == _ids(derived), (
        f"the recorded set disagrees with the truth after {state}:"
        f" recorded {_ids(recorded)} vs derived {_ids(derived)}"
    )
    assert recorded_total == derived_total, (
        f"the recorded total {recorded_total} disagrees with the truth {derived_total}"
        f" after {state}"
    )
    # …and the reporting surface reads the same recorded set: `stats()` used to answer this
    # total with its own derived `COUNT(*)`, so a missed reconcile would have shown there
    # first, in the one number an owner looks at.
    reported = catalog.stats()["gram_index"]["uncovered"]
    assert reported == catalog._gram_uncovered_count_derived(), (
        f"stats() reports {reported} uncovered after {state}, the walk says"
        f" {catalog._gram_uncovered_count_derived()}"
    )
    # …and the covered count beside it is the arithmetic (`live trigram − recorded gap`), so
    # it stands or falls on the same recorded set: the number of documents that hold a gram
    # must still equal the count of distinct doc_ids in `doc_grams`.
    covered = catalog.stats()["gram_index"]["documents"]
    assert covered == catalog._gram_covered_count_derived(), (
        f"stats() reports {covered} covered documents after {state}, the posting table"
        f" holds {catalog._gram_covered_count_derived()}"
    )


def _catalog(tmp_path: pathlib.Path) -> Catalog:
    catalog = Catalog(tmp_path / "db", create=True)
    for name, body in TRIGRAM_DOCS:
        catalog.add(name, body.encode(), tokenizer="trigram")
    return catalog


def test_the_two_arms_agree_after_every_write_path(tmp_path: pathlib.Path) -> None:
    """Every path that writes grams or flags is a chance to leave the set wrong.

    The five states below are the whole mutation surface: a new document (`_grams_insert`),
    a document the trigram index never held (a `unicode61` one — it must never enter the set),
    a superseding write (`add()` → `_unindex` → `_grams_delete`), a tombstone (`delete()`), and
    a document that lost its grams without being unindexed (the state a damaged blob leaves).
    """
    with _catalog(tmp_path) as catalog:
        _assert_agree(catalog, "a fresh catalog")

        catalog.add("prose.txt", b"plain ascii prose, one word at a time")
        _assert_agree(catalog, "adding a unicode61 document")

        catalog.add("a.txt", "今天天气更好".encode(), tokenizer="trigram")
        _assert_agree(catalog, "superseding a trigram document")

        catalog.delete("b.txt")
        _assert_agree(catalog, "deleting a trigram document")

        victim = catalog._conn.execute(
            "SELECT doc_id FROM documents WHERE path = 'c.txt' AND deleted = 0"
        ).fetchone()["doc_id"]
        catalog._conn.execute(GRAMS_DELETE_SQL, (victim,))
        catalog._reconcile_gram_gap(victim)
        recorded, _ = catalog._gram_uncovered()
        assert _ids(recorded) == [victim], "a document that lost its grams is not recorded"
        _assert_agree(catalog, "a document losing its grams")

        catalog.delete("c.txt")
        _assert_agree(catalog, "deleting the uncovered document")


def test_a_unicode61_document_never_enters_the_set(tmp_path: pathlib.Path) -> None:
    """The set is about the SHORT-QUERY path, which only covers the trigram index.

    A prose document is answered by the word index, so recording it as uncovered would make
    every short query scan a document it was never responsible for — slow, and a lie about
    what the flag means.
    """
    with Catalog(tmp_path / "db", create=True) as catalog:
        catalog.add("prose.txt", b"plain ascii prose")
        assert catalog._gram_uncovered() == ([], 0)
        rows = catalog._conn.execute("SELECT doc_id FROM doc_gram_gap").fetchall()
        assert rows == [], "a unicode61 document was recorded as a gram gap"


def test_a_v3_catalog_is_migrated_in_place_and_nobody_re_ingests(tmp_path: pathlib.Path) -> None:
    """ADR-0029's third rule: the migration cannot make the owner re-ingest.

    The catalog is put back into the v3 shape by hand — table dropped, version stamped — with
    one document already uncovered, which is the state a v3 catalog could legitimately be in
    (a blob that failed verification, a backfill that never finished). Opening it must build
    the table, record that document, keep every row, and keep answering queries.
    """
    root = tmp_path / "db"
    with _catalog(tmp_path) as catalog:
        victim = catalog._conn.execute(
            "SELECT doc_id FROM documents WHERE path = 'b.txt'"
        ).fetchone()["doc_id"]
        catalog._conn.execute(GRAMS_DELETE_SQL, (victim,))
        catalog._conn.commit()  # the raw statement is outside the Catalog's own transactions
        before = catalog._conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        blobs_before = catalog._conn.execute("SELECT COUNT(*) FROM blobs").fetchone()[0]
        catalog._conn.execute("DROP TABLE doc_gram_gap")
        catalog._conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', '3')"
        )
        catalog._conn.commit()

    with Catalog(root) as catalog:  # opening, not creating, is what migrates
        tables = {
            row["name"]
            for row in catalog._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert "doc_gram_gap" in tables, "the migration did not create the recorded set"
        version = catalog._conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()["value"]
        assert version == str(SCHEMA_VERSION) == "5", f"the catalog reports schema {version}"
        assert catalog._conn.execute(
            "SELECT COUNT(*) FROM documents"
        ).fetchone()[0] == before, "the migration changed the document rows"
        assert catalog._conn.execute(
            "SELECT COUNT(*) FROM blobs"
        ).fetchone()[0] == blobs_before, "the migration rewrote the payload store"
        _assert_agree(catalog, "the v3 -> v4 migration")
        recorded, _ = catalog._gram_uncovered()
        assert _ids(recorded) == [victim], (
            "the migration left the uncovered document looking covered — the silent wrong answer"
        )
        # …and the short query still answers through the scan, which is what the set is for.
        assert [h.path for h in catalog.search("我们")] == ["b.txt"]


def test_a_blob_that_failed_verification_is_recorded_by_the_backfill(
    tmp_path: pathlib.Path,
) -> None:
    """The backfill is the one path that can leave a document uncovered and still succeed.

    It skips a blob that will not verify rather than failing the open, so the document gets no
    grams — and if it is not reconciled it is exactly the silent miss. `_backfill_grams()` runs
    with `doc_grams` emptied, which is the state it exists to repair.
    """
    root = tmp_path / "db"
    with _catalog(tmp_path) as catalog:
        victim = catalog._conn.execute(
            "SELECT doc_id, blob_sha256 FROM documents WHERE path = 'b.txt'"
        ).fetchone()
        blob = next((root / "blobs").rglob(f"{victim['blob_sha256']}.lxz"))
        blob.write_bytes(b"not an archive")
        catalog._conn.execute("DELETE FROM doc_grams")
        catalog._conn.execute("DELETE FROM doc_gram_gap")
        catalog._conn.commit()
        catalog._backfill_grams()
        _assert_agree(catalog, "a backfill over a damaged blob")
        recorded, _ = catalog._gram_uncovered()
        assert _ids(recorded) == [victim["doc_id"]], (
            "the backfill skipped the damaged blob and left it looking covered"
        )


def test_a_missed_reconcile_is_what_the_differential_test_would_catch(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove the comparison above can go red — otherwise it is decoration.

    The mutation is the design's real failure mode: a write path that drops grams and does not
    reconcile. `_grams_delete` is the path, so its reconcile call is what is removed here; the
    recorded set then still says "covered" while the truth has one uncovered document.
    """
    with _catalog(tmp_path) as catalog:
        victim = catalog._conn.execute(
            "SELECT doc_id FROM documents WHERE path = 'a.txt'"
        ).fetchone()["doc_id"]

        real_reconcile = catalog._reconcile_gram_gap
        monkeypatch.setattr(catalog, "_reconcile_gram_gap", lambda doc_id: None)
        catalog._grams_delete(victim)  # the write, minus the call
        monkeypatch.setattr(catalog, "_reconcile_gram_gap", real_reconcile)

        recorded, _ = catalog._gram_uncovered()
        derived, _ = catalog._gram_uncovered_derived()
        assert _ids(derived) == [victim], "the derived walk is the truth here"
        assert _ids(recorded) == [], "the unreconciled set does not know yet"
        assert _ids(recorded) != _ids(derived), (
            "the differential assertion would have stayed green on a silent miss"
        )


def test_the_recorded_read_does_not_walk_the_documents_table(tmp_path: pathlib.Path) -> None:
    """The read must SEEK the set, not scan the corpus — the planner is the judge.

    A `CROSS JOIN` pins the loop order to `doc_gram_gap` (the same device `GRAMS_LOOKUP_SQL`
    uses). Without it a planner free to drive from `documents` gives the walk back with the
    table's name still in the statement, which is why the plan is asserted rather than the SQL.
    """
    from lexora.catalog import GRAM_GAP_READ_SQL

    with _catalog(tmp_path) as catalog:
        plan = [
            row["detail"]
            for row in catalog._conn.execute("EXPLAIN QUERY PLAN " + GRAM_GAP_READ_SQL, (5,))
        ]
    joined = " | ".join(plan)
    assert plan[0].startswith("SCAN g"), (
        f"the read does not drive from the recorded set (alias `g`): {joined}"
    )
    assert "SEARCH d USING INTEGER PRIMARY KEY" in joined, (
        f"the read does not seek `documents` by the row it found: {joined}"
    )
    assert not any(d.startswith("SCAN d") or d.startswith("SCAN documents") for d in plan), (
        f"the read scans the documents table: {joined}"
    )


def test_the_schema_version_says_v5() -> None:
    """The version is a promise: v4 reconciled a gap row, v5 carries the blob bytes on the
    document row (the LEFT JOIN `stats()` ran once per document row)."""
    assert SCHEMA_VERSION == 5
    assert sqlite3.sqlite_version_info >= (3, 8, 0)


def test_the_stats_total_is_a_seek_of_the_recorded_set(tmp_path: pathlib.Path) -> None:
    """`stats()` was the last read path still walking the corpus (ADR-0029 left it alone).

    It answered `gram_index.uncovered` with its own derived `COUNT(*)` over `documents`. The
    planner is the judge here for the same reason as the row read: a statement that still says
    `doc_gram_gap` can be planned from `documents` and cost the corpus all the same.
    """
    from lexora.catalog import GRAM_GAP_COUNT_SQL

    with _catalog(tmp_path) as catalog:
        plan = [
            row["detail"]
            for row in catalog._conn.execute("EXPLAIN QUERY PLAN " + GRAM_GAP_COUNT_SQL)
        ]
    joined = " | ".join(plan)
    assert plan[0].startswith("SCAN g"), (
        f"the count does not drive from the recorded set (alias `g`): {joined}"
    )
    assert "SEARCH d USING INTEGER PRIMARY KEY" in joined, (
        f"the count does not seek `documents` by the row it found: {joined}"
    )
    assert not any(d.startswith("SCAN d") or d.startswith("SCAN documents") for d in plan), (
        f"the count scans the documents table: {joined}"
    )


def test_the_stats_total_goes_stale_on_a_missed_reconcile(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove the stats() comparison in `_assert_agree` can fail — a report that cannot is decoration.

    Same mutation as the row test: a write path drops grams and does not reconcile. The
    recorded total then under-reports, and `stats()` — which used to be immune because it
    walked the truth itself — under-reports with it. That is the price of reading the set.
    """
    with _catalog(tmp_path) as catalog:
        victim = catalog._conn.execute(
            "SELECT doc_id FROM documents WHERE path = 'a.txt'"
        ).fetchone()["doc_id"]

        real_reconcile = catalog._reconcile_gram_gap
        monkeypatch.setattr(catalog, "_reconcile_gram_gap", lambda doc_id: None)
        catalog._grams_delete(victim)
        monkeypatch.setattr(catalog, "_reconcile_gram_gap", real_reconcile)

        assert catalog._gram_uncovered_count_derived() == 1, "the walk is the truth here"
        assert catalog.stats()["gram_index"]["uncovered"] == 0, (
            "the recorded read does not know yet, and stats() reads it"
        )
        assert catalog.stats()["gram_index"]["uncovered"] != (
            catalog._gram_uncovered_count_derived()
        ), "the stats comparison would have stayed green on a silent miss"


def test_the_stats_total_is_flat_in_the_corpus_and_the_walk_is_not(
    tmp_path: pathlib.Path,
) -> None:
    """The measurement the row asked for, on the 65-document shape ADR-0029 quotes.

    Both arms answer the same number. The derived one costs the corpus (15.23 VM steps per
    live document at 65 documents); the recorded one seeks an empty set, so its cost is the
    same at 5 documents as at 65. Measured with a progress handler at granularity 1, so
    `vm_steps` is SQLite's own work for the statement.
    """
    from lexora.catalog import GRAM_GAP_COUNT_SQL, GRAMS_UNCOVERED_COUNT_SQL

    def steps(catalog: Catalog, statement: str) -> int:
        ticks = [0]

        def tick() -> int:
            ticks[0] += 1
            return 0

        catalog._conn.set_progress_handler(tick, 1)
        try:
            catalog._conn.execute(statement).fetchone()
        finally:
            catalog._conn.set_progress_handler(None, 0)
        return ticks[0]

    with Catalog(tmp_path / "db", create=True) as catalog:
        at: dict[int, tuple[int, int, int]] = {}
        for n in range(1, 66):
            catalog.add(f"doc{n:03d}.txt", f"第{n}份文档 内容".encode(), tokenizer="trigram")
            if n in (5, 65):
                recorded = steps(catalog, GRAM_GAP_COUNT_SQL)
                derived = steps(catalog, GRAMS_UNCOVERED_COUNT_SQL)
                assert catalog.stats()["gram_index"]["uncovered"] == 0
                assert catalog._gram_uncovered_count_derived() == 0
                at[n] = (recorded, derived, n)

    recorded_5, derived_5, _ = at[5]
    recorded_65, derived_65, _ = at[65]
    # The property is FLATNESS, not an exact number of steps: SQLite's step count for a seek
    # of an empty set is 14 on 3.40 and 27 on the runner's build, and it is not even monotonic
    # (27 at 5 documents, 14 at 65) — asserting equality between two sizes asserted the
    # interpreter's build, not the design, and it went red on CI while the design was intact.
    # So the bounds are the ones that cannot be true of a walk: the recorded count at 65
    # documents must not cost more than the walk costs at FIVE, and the walk must be the one
    # that grows.
    assert recorded_65 <= derived_5, (
        f"the recorded count is not flat: {recorded_5} steps at 5 documents, {recorded_65}"
        f" at 65 — against a walk that costs {derived_5} at 5 and {derived_65} at 65"
    )
    assert derived_65 > derived_5 * 5, (
        f"the derived count did not grow the way the walk does: {derived_5} steps at 5"
        f" documents, {derived_65} at 65 — the comparison proves nothing"
    )
    assert recorded_65 < derived_65, (
        f"reading the set ({recorded_65}) costs what walking the corpus costs ({derived_65})"
    )


def test_the_count_only_counts_the_documents_the_short_query_owns(
    tmp_path: pathlib.Path,
) -> None:
    """The set is about the TRIGRAM path; a stale row for anything else must not be counted.

    Every write path reconciles from the truth, so this state should not be reachable — which
    is why the predicate is asserted rather than hoped for: a gap row left behind for a prose
    document (a tokenizer changed under an older catalog, a hand repair) would make `stats()`
    report a gap the short query never had. The derived arm is the truth it is held to.
    """
    with Catalog(tmp_path / "db", create=True) as catalog:
        catalog.add("prose.txt", b"plain ascii prose")
        catalog.add("han.txt", "今天天气很好".encode(), tokenizer="trigram")
        prose_id = catalog._conn.execute(
            "SELECT doc_id FROM documents WHERE path = 'prose.txt'"
        ).fetchone()["doc_id"]
        catalog._conn.execute(
            "INSERT OR IGNORE INTO doc_gram_gap(doc_id) VALUES (?)", (prose_id,)
        )
        catalog._conn.commit()
        assert catalog._gram_uncovered_count() == 0, (
            "a prose document was counted as a gram gap"
        )
        assert catalog.stats()["gram_index"]["uncovered"] == 0
        _assert_agree(catalog, "a stale gap row for a prose document")


def test_the_stats_covered_total_is_the_arithmetic_and_the_scan_agrees(
    tmp_path: pathlib.Path,
) -> None:
    """`gram_index.documents` is now `live trigram − recorded gap`, not a walk of the postings.

    The number beside `grams` was the largest one left in the report: `COUNT(DISTINCT doc_id)
    FROM doc_grams` is a covering scan of every posting row (6,321 VM steps at 65 documents,
    against 9 for `grams` itself). The replacement reads two numbers `stats()` already has —
    the live trigram documents it counts for `by_tokenizer`, and the recorded gap — so this
    test holds the arithmetic to the posting table it is a copy of, in every state a catalog
    can be in, and checks the count is right in each.
    """
    with _catalog(tmp_path) as catalog:
        assert catalog.stats()["gram_index"]["documents"] == 3
        assert catalog._gram_covered_count_derived() == 3

        catalog.add("prose.txt", b"plain ascii prose, one word at a time")
        assert catalog.stats()["gram_index"]["documents"] == 3

        catalog.add("a.txt", "今天天气更好".encode(), tokenizer="trigram")
        assert catalog.stats()["gram_index"]["documents"] == 3

        catalog.delete("b.txt")
        assert catalog.stats()["gram_index"]["documents"] == 2

        victim = catalog._conn.execute(
            "SELECT doc_id FROM documents WHERE path = 'c.txt' AND deleted = 0"
        ).fetchone()["doc_id"]
        catalog._conn.execute(GRAMS_DELETE_SQL, (victim,))
        catalog._reconcile_gram_gap(victim)
        # The document is live and trigram, it is recorded as a gap, so it is not covered:
        # the arithmetic and the posting table both say 1.
        assert catalog.stats()["gram_index"]["documents"] == 1
        assert catalog._gram_covered_count_derived() == 1

        catalog.delete("c.txt")
        assert catalog.stats()["gram_index"]["documents"] == 1


def test_the_stats_covered_total_goes_stale_on_a_missed_reconcile(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove the covered-count comparison can fail — a report that cannot is decoration.

    A write path drops grams and does not reconcile: the recorded gap stays empty, so the
    arithmetic over-reports by exactly the documents that lost their grams. That is the same
    failure `_assert_agree` prices for `uncovered`, seen from the other side.
    """
    with _catalog(tmp_path) as catalog:
        victim = catalog._conn.execute(
            "SELECT doc_id FROM documents WHERE path = 'a.txt'"
        ).fetchone()["doc_id"]

        real_reconcile = catalog._reconcile_gram_gap
        monkeypatch.setattr(catalog, "_reconcile_gram_gap", lambda doc_id: None)
        catalog._grams_delete(victim)
        monkeypatch.setattr(catalog, "_reconcile_gram_gap", real_reconcile)

        assert catalog._gram_covered_count_derived() == 2, "the posting table is the truth here"
        assert catalog.stats()["gram_index"]["documents"] == 3, (
            "the arithmetic does not know yet, and stats() reads it"
        )
        assert catalog.stats()["gram_index"]["documents"] != (
            catalog._gram_covered_count_derived()
        ), "the covered-count comparison would have stayed green on a silent miss"


def test_the_stats_report_no_longer_runs_the_posting_scan(tmp_path: pathlib.Path) -> None:
    """The statement is named once, as the oracle, and `stats()` does not run it.

    A structural guard first: the derived statement may exist only as
    `GRAM_COVERED_COUNT_SQL`. Putting the `COUNT(DISTINCT doc_id)` back into `stats()` turns
    this red, which is the mutation this test is here for.

    Then the measurement, on the 65-document shape ADR-0029 quotes: the whole report must now
    cost less than the statement it used to run on its own, and the derived count is the arm
    that grows with the corpus.
    """
    from lexora import catalog as catalog_module
    from lexora.catalog import GRAM_COVERED_COUNT_SQL

    source = pathlib.Path(catalog_module.__file__).read_text(encoding="utf-8")
    executable = [
        line for line in source.splitlines()
        if "COUNT(DISTINCT doc_id)" in line and not line.lstrip().startswith("#")
    ]
    assert len(executable) == 1, (
        f"the derived statement is executed in {len(executable)} places, not one:"
        f" {executable}"
    )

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
        at: dict[int, tuple[int, int]] = {}
        for n in range(1, 66):
            catalog.add(f"doc{n:03d}.txt", f"第{n}份文档 内容".encode(), tokenizer="trigram")
            if n in (5, 65):
                whole = cost(catalog, catalog.stats)
                derived = cost(
                    catalog,
                    lambda: catalog._conn.execute(GRAM_COVERED_COUNT_SQL).fetchone(),
                )
                assert catalog.stats()["gram_index"]["documents"] == (
                    catalog._gram_covered_count_derived()
                )
                at[n] = (whole, derived)

    whole_5, derived_5 = at[5]
    whole_65, derived_65 = at[65]
    assert whole_65 < derived_65, (
        f"the report still costs what the posting scan costs: stats() {whole_65} steps at 65"
        f" documents against {derived_65} for `COUNT(DISTINCT doc_id)` alone"
    )
    assert derived_65 > derived_5 * 5, (
        f"the derived count did not grow the way the scan does: {derived_5} steps at 5"
        f" documents, {derived_65} at 65 — the comparison proves nothing"
    )

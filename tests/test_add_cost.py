"""The write path, measured: what one `add()` costs at 65 documents, and where it goes.

Row 7's note (2026-12-30) closed the READ path and named the next honest increment:
"measure what an `add()` of a new document costs at 65 documents and name the largest
single statement in it before changing anything." That measurement was taken with
SQLite's own instrument — a progress handler at granularity 1, the same one the
read-path tests use — and attributed per statement through the trace callback: one
`add()` of a new trigram document at 65 documents cost **1,496 VM steps**, of which
**1,127 — 76.5% — were the 49 executions of
`INSERT OR IGNORE INTO doc_grams(gram, doc_id) VALUES (?, ?)`, one per distinct gram**
(`_grams_insert`, an `executemany` over the document's grams).

**This file now holds the second measurement, after the loop was batched (2026-12-31).**
`_grams_insert` writes the document's grams in multi-row `INSERT OR IGNORE ... VALUES
(?, ?), (?, ?), ...` statements of `GRAM_INSERT_CHUNK` (100) pairs — one statement for a
document of 49 grams instead of 49 — and hands them over sorted by gram, so the
`WITHOUT ROWID` primary key and `doc_grams_by_doc` are filled in key order. One `add()`
at 65 documents now costs **1,355 VM steps**, down from 1,496 (**−141, −9.4%**), and the
gram insert is **989 of the 1,335 attributed steps (74.1%)** in **one** statement.
What is left of it is per row, not per statement — ~20 VM steps for each gram's two
b-tree inserts — which is the part batching cannot reach.

These tests hold both facts: the new total and share, and that the loop is one statement
per chunk (not per gram). They go red if the statement shape changes back or the cost
drifts.

**And the third measurement (2026-12-31), the next target the row named: the `doc_gram_gap`
reconcile.** ADR-0029 makes one document write run TWO statements — `GRAM_GAP_CLEAR_SQL`
(`DELETE FROM doc_gram_gap WHERE doc_id = ?`) then `GRAM_GAP_RECONCILE_SQL` (an
`INSERT OR IGNORE ... SELECT` that re-derives the row from the truth). Measured in one
`add()` at 65 documents: **8 VM steps for the clear and 31 for the reconcile, 39 of the
1,335 attributed — 2.9 %**. The question the row asked was whether ONE statement does the
same work, and it does not: the two halves move the row in opposite directions (a
document that has just gained grams must LEAVE the set, one that has just lost them must
ENTER it), SQLite has no `MERGE` and no data-modifying CTE, and each single-statement
candidate is shown below to leave the recorded set disagreeing with the derived walk in
one state. So the pair stays — measured, not assumed — and its cost is pinned here: the
trace must show exactly one clear and one reconcile per `add()`, and their sum must stay
in the band. Nothing in the code changed.

**And the fourth measurement (2027-01-02), the next target the row named: which index the
`documents` INSERT pays for.** The INSERT is 76 VM steps of the 1,355 attributed (5.6 %)
and maintains three indexes. Taking each one away in turn, inside the same one-`add()` at
65 documents: the `UNIQUE(path, version)` auto-index (the table rebuilt without the
constraint, because SQLite refuses to DROP it) is **14 of the 76 steps — 18.4 %**, more
than the other two together; `documents_live` is **4** (76 -> 72) and `documents_path`
**3** (76 -> 73); both named indexes together are 9 (76 -> 67). And **none of the three
can go**: taking any one away makes the whole `add()` MORE expensive — 1,355 becomes
1,364 (no UNIQUE), 1,370 (both named), 1,375 (`documents_live`), 1,376 (`documents_path`),
because the same indexes are read by the `MAX(version)` lookup, the supersede SELECT and
the `doc_gram_gap` reconcile walk that run beside the insert. So the schema was left
alone, and this file pins the cost. Nothing in the code changed.
"""

from __future__ import annotations

import collections
import math
import pathlib
import re
import sqlite3

import pytest

from lexora.catalog import (
    GRAM_GAP_CLEAR_SQL,
    GRAM_GAP_RECONCILE_SQL,
    GRAM_INSERT_CHUNK,
    Catalog,
)

# The statement the gram loop runs, exactly as `_grams_insert` writes it: the first pair
# of the multi-row VALUES list, with its literals collapsed by `_family`.
GRAM_INSERT = "INSERT OR IGNORE INTO doc_grams(gram, doc_id) VALUES (?, N)"

# 64 documents already in the catalog, then the 65th is the one measured.
FIXTURE_DOCS = 64
BODY = "第{n}份文档 内容 about topic{n}"


def _body(n: int) -> bytes:
    return BODY.format(n=n).encode()


def _family(sql: str) -> str:
    """The statement text with its literals collapsed, so one family is one bucket."""
    flat = " ".join(sql.split())
    flat = re.sub(r"'[^']*'", "?", flat)
    flat = re.sub(r"\b\d+\b", "N", flat)
    return flat[:120]


def _measure_add(catalog: Catalog, path: str, body: bytes) -> tuple[collections.Counter, dict]:
    """Run one `add()` and attribute every VM step to the statement that spent it.

    Returns (steps by statement, executions by statement). The trace callback fires when
    a statement starts, so the ticks a progress handler raises while it runs are charged
    to it — the same attribution `_steps()` gives the whole call, per statement.
    """
    conn = catalog._conn
    steps: collections.Counter = collections.Counter()
    runs: dict[str, int] = collections.defaultdict(int)
    current = [None]

    def tick() -> int:
        if current[0] is not None:
            steps[current[0]] += 1
        return 0

    def trace(sql: str) -> None:
        current[0] = _family(sql)
        runs[current[0]] += 1

    conn.set_progress_handler(tick, 1)
    conn.set_trace_callback(trace)
    try:
        catalog.add(path, body, tokenizer="trigram")
    finally:
        conn.set_trace_callback(None)
        conn.set_progress_handler(None, 0)
    return steps, dict(runs)


def _steps(conn, fn) -> int:
    """SQLite's own work for one call: a progress handler at granularity 1."""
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


def _catalog_at_64(tmp_path: pathlib.Path) -> Catalog:
    catalog = Catalog(tmp_path / "db", create=True)
    for n in range(1, FIXTURE_DOCS + 1):
        catalog.add(f"doc{n:03d}.txt", _body(n), tokenizer="trigram")
    return catalog


def test_add_at_65_documents_spends_three_quarters_of_its_steps_in_the_gram_insert(
    tmp_path: pathlib.Path,
) -> None:
    """The largest single statement in one `add()` is still the `doc_grams` insert.

    The total is pinned at the batched figure (1,355, down from 1,496), the share is
    pinned, and the statement is named by its text so a different statement taking the
    top spot turns this red rather than passing quietly.
    """
    with _catalog_at_64(tmp_path) as catalog:
        conn = catalog._conn
        whole = _steps(
            conn,
            lambda: catalog.add("doc065.txt", _body(65), tokenizer="trigram"),
        )
        # `whole` just added doc065; the attributed run is the next one, doc066.
        steps, runs = _measure_add(catalog, "doc066.txt", _body(66))

    attributed = sum(steps.values())
    gram = next((s for s in steps if s.startswith(GRAM_INSERT)), None)
    assert gram is not None, (
        "the doc_grams insert is not in the trace of one add() — the gram loop is gone"
        " or the statement changed shape; re-measure before changing this test"
    )

    assert attributed >= 0.95 * whole, (
        f"the per-statement attribution ({attributed} steps) covers less than 95% of the"
        f" whole add() ({whole} steps) — the attribution is no longer measuring the call"
    )
    assert 1_250 <= whole <= 1_450, (
        f"one add() at 65 documents costs {whole} VM steps, not ~1,355 — the write path"
        " changed; re-measure and update the row's number"
    )

    gram_steps = steps[gram]
    share = gram_steps / attributed
    assert share > 0.70, (
        f"the doc_grams insert is now {share:.1%} of one add() ({gram_steps} of"
        f" {attributed} VM steps), not ~74% — the largest single statement moved"
    )
    largest = max(steps, key=lambda s: steps[s])
    assert largest == gram, (
        f"the largest single statement in one add() is now {largest!r}"
        f" ({steps[largest]} steps), not the doc_grams insert ({gram_steps} steps)"
    )
    runner_up = max((v for k, v in steps.items() if k != gram), default=0)
    assert gram_steps > 3 * runner_up, (
        f"the doc_grams insert ({gram_steps}) is no longer clearly the largest — the next"
        f" statement is {runner_up} VM steps"
    )


def test_the_gram_loop_runs_one_statement_per_chunk_not_per_gram(
    tmp_path: pathlib.Path,
) -> None:
    """Why the total fell: the document's grams go in ONE statement, not 49.

    The grams are counted from the catalog's own `_grams()` so the expectation cannot
    drift from the code that produces them. The trace must show one execution per
    `GRAM_INSERT_CHUNK`-sized chunk — one for this document — and the cost that remains
    is per row (~20 VM steps for each gram's two b-tree inserts), not per statement.
    """
    with _catalog_at_64(tmp_path) as catalog:
        expected_grams = (
            catalog._grams("doc066.txt") | catalog._grams(_body(66).decode("utf-8"))
        )
        steps, runs = _measure_add(catalog, "doc066.txt", _body(66))

    gram = next((s for s in steps if s.startswith(GRAM_INSERT)), None)
    assert gram is not None, "the doc_grams insert is not in the trace of one add()"

    assert len(expected_grams) <= GRAM_INSERT_CHUNK, (
        f"the fixture document carries {len(expected_grams)} grams, more than one chunk"
        f" ({GRAM_INSERT_CHUNK}) — this test is about the single-chunk case"
    )
    assert runs[gram] == 1, (
        f"the gram loop ran {runs[gram]} statements for {len(expected_grams)} distinct"
        " grams — it is no longer one batched statement"
    )
    assert len(expected_grams) > 20, (
        f"the fixture document carries only {len(expected_grams)} grams — too small to"
        " say anything about the loop's cost"
    )
    per_gram = steps[gram] / len(expected_grams)
    assert 10 <= per_gram <= 40, (
        f"each gram costs {per_gram:.1f} VM steps, not ~20 — the table or its indexes"
        " changed shape"
    )


def test_a_document_longer_than_one_chunk_is_written_in_chunks_and_completely(
    tmp_path: pathlib.Path,
) -> None:
    """The chunk boundary: more grams than `GRAM_INSERT_CHUNK` is split, not truncated.

    A document of 150 distinct CJK characters carries 150 unigrams and 149 bigrams. The
    trace must show one statement per chunk (`ceil(grams / chunk)`) and the table must
    hold every one of those grams afterwards — a chunk that dropped its tail would be
    invisible to the read tests, which only ask for grams they know about.
    """
    body = "".join(chr(0x4E00 + i) for i in range(150)).encode("utf-8")
    with Catalog(tmp_path / "db", create=True) as catalog:
        expected = catalog._grams("doc.txt") | catalog._grams(body.decode("utf-8"))
        assert len(expected) > 2 * GRAM_INSERT_CHUNK, (
            f"the fixture carries only {len(expected)} grams — not enough chunks to test"
        )
        steps, runs = _measure_add(catalog, "doc.txt", body)
        gram = next((s for s in steps if s.startswith(GRAM_INSERT)), None)
        assert gram is not None, "the doc_grams insert is not in the trace of one add()"
        assert runs[gram] == math.ceil(len(expected) / GRAM_INSERT_CHUNK), (
            f"the gram loop ran {runs[gram]} statements for {len(expected)} grams in"
            f" chunks of {GRAM_INSERT_CHUNK}"
        )
        stored = {
            row["gram"]
            for row in catalog._conn.execute(
                "SELECT gram FROM doc_grams WHERE doc_id ="
                " (SELECT doc_id FROM documents WHERE path = 'doc.txt')"
            )
        }
    assert stored == expected, (
        f"{len(expected - stored)} grams were dropped and {len(stored - expected)} are"
        " extra — a chunk did not land whole"
    )


# The two halves of the ADR-0029 reconcile, as `_reconcile_gram_gap` writes them: the
# DELETE and the INSERT ... SELECT, each collapsed to the family `_family` gives them.
GRAM_GAP_CLEAR = "DELETE FROM doc_gram_gap"
GRAM_GAP_RECONCILE = "INSERT OR IGNORE INTO doc_gram_gap"


def test_the_reconcile_is_two_statements_and_under_five_percent_of_one_add(
    tmp_path: pathlib.Path,
) -> None:
    """What the `doc_gram_gap` reconcile costs inside one `add()` at 65 documents.

    The row's next step was to MEASURE this before changing it. Measured: the clear is 8
    VM steps and the reconcile 31, 39 of the 1,335 attributed — 2.9 % of one `add()` — in
    exactly two statements, one execution each. The band is the pin: a reconcile that grew,
    or a second one per write (ADR-0029 quotes ONE per document write), turns this red.
    """
    with _catalog_at_64(tmp_path) as catalog:
        steps, runs = _measure_add(catalog, "doc066.txt", _body(66))

    attributed = sum(steps.values())
    clear = next((s for s in steps if s.startswith(GRAM_GAP_CLEAR)), None)
    reconcile = next((s for s in steps if s.startswith(GRAM_GAP_RECONCILE)), None)
    assert clear is not None, (
        "the reconcile's clear is not in the trace of one add() — the gap row is no longer"
        " cleared before it is re-derived (ADR-0029 rule 1)"
    )
    assert reconcile is not None, (
        "the reconcile's INSERT ... SELECT is not in the trace of one add() — the gap row"
        " is no longer re-derived from the truth"
    )

    assert runs[clear] == 1, (
        f"the clear ran {runs[clear]} times in one add(), not once — a write path is"
        " reconciling twice"
    )
    assert runs[reconcile] == 1, (
        f"the reconcile ran {runs[reconcile]} times in one add(), not once — a write path"
        " is reconciling twice"
    )

    total = steps[clear] + steps[reconcile]
    assert 25 <= total <= 60, (
        f"the reconcile costs {total} VM steps in one add() at 65 documents (clear"
        f" {steps[clear]} + reconcile {steps[reconcile]}), not ~39 — the two statements"
        " changed shape; re-measure before changing this band"
    )
    assert total / attributed < 0.05, (
        f"the reconcile is now {total / attributed:.1%} of one add() ({total} of"
        f" {attributed} VM steps), not ~2.9 % — ADR-0029's quoted price has moved"
    )


def test_no_single_statement_does_both_halves_of_the_reconcile(
    tmp_path: pathlib.Path,
) -> None:
    """Why the reconcile stays TWO statements: each single-statement candidate is wrong.

    The halves move the row in opposite directions, and one statement cannot both insert
    and delete (SQLite has no MERGE and no data-modifying CTE). That is not argued here —
    it is run. Candidate A is the reconcile alone, with the clear dropped: a document that
    has just gained grams KEEPS the gap row it should have left, and the recorded set now
    disagrees with the derived walk. Candidate B is the clear alone: a live trigram
    document with no gram is never put back, and the recorded set again disagrees. Both
    comparisons are the same ones `tests/test_gram_gap.py` uses as the oracle, so a wrong
    answer here is the silent one ADR-0029 says is worse than any slowness.
    """
    # A — the reconcile INSERT on its own: the row that should leave the set stays.
    with Catalog(tmp_path / "a", create=True) as catalog:
        doc_id = catalog.add("", b"", tokenizer="trigram").doc_id
        in_set = [r["doc_id"] for r in catalog._conn.execute(
            "SELECT doc_id FROM doc_gram_gap"
        )]
        assert in_set == [doc_id], (
            "the empty document is not in the gap set — the fixture does not build the"
            " state this candidate is supposed to fail in"
        )
        # It gains a gram, exactly as `_grams_insert` would leave it, and ONLY the
        # reconcile runs: no clear.
        catalog._conn.execute(
            "INSERT OR IGNORE INTO doc_grams(gram, doc_id) VALUES (?, ?)", ("ab", doc_id)
        )
        catalog._conn.execute(GRAM_GAP_RECONCILE_SQL, (doc_id,))
        recorded, recorded_total = catalog._gram_uncovered()
        derived, derived_total = catalog._gram_uncovered_derived()
        assert [r["doc_id"] for r in recorded] == [doc_id], (
            "the row left the gap set without a clear — the fixture no longer builds the"
            " state candidate A fails in"
        )
        assert derived_total == 0, (
            f"the derived walk still calls {derived_total} documents uncovered — the"
            " document does hold a gram, so this candidate is not the wrong one"
        )
        assert recorded_total != derived_total, (
            "the reconcile alone agreed with the truth after all — one statement would do"
            " the whole reconcile and this test is decoration"
        )

    # B — the clear on its own: the row that should be re-derived never comes back.
    with Catalog(tmp_path / "b", create=True) as catalog:
        doc_id = catalog.add("", b"", tokenizer="trigram").doc_id
        catalog._conn.execute(GRAM_GAP_CLEAR_SQL, (doc_id,))
        recorded, recorded_total = catalog._gram_uncovered()
        derived, derived_total = catalog._gram_uncovered_derived()
        assert derived_total == 1, (
            f"the derived walk calls {derived_total} documents uncovered, not 1 — the"
            " fixture no longer builds the state candidate B fails in"
        )
        assert recorded_total == 0, (
            f"the recorded set still holds {recorded_total} rows after the clear — the"
            " clear is not the statement under test"
        )
        assert recorded_total != derived_total, (
            "the clear alone agreed with the truth after all — one statement would do the"
            " whole reconcile and this test is decoration"
        )


# ---------------------------------------------------------------------------
# The fourth measurement (2027-01-02): WHICH INDEX the `documents` INSERT pays for.

#: The `documents` INSERT as `add()` writes it — the family `_family` gives it.
DOCUMENTS_INSERT = "INSERT INTO documents"

#: The three indexes the INSERT maintains: the `UNIQUE(path, version)` auto-index
#: (SQLite creates it, `sqlite_autoindex_documents_1`) and the two named ones.
#: The auto-index cannot be dropped — SQLite refuses, which is why the probe rebuilds
#: the table without the constraint instead of dropping an index.
DOCUMENTS_INDEXES = ("documents_path", "documents_live")


def _doc_insert_steps(steps: collections.Counter) -> int:
    """The steps one `add()` spent in the `documents` INSERT — its one family."""
    family = next((s for s in steps if s.startswith(DOCUMENTS_INSERT)), None)
    assert family is not None, (
        "the documents INSERT is not in the trace of one add() — the statement changed"
        " shape; re-measure before changing this test"
    )
    return steps[family]


def _measure_after(
    tmp: pathlib.Path, mutate
) -> tuple[int, int, collections.Counter, dict]:
    """One `add()` at 65 documents after `mutate(conn)` — (whole, insert, steps, runs)."""
    with _catalog_at_64(tmp) as catalog:
        mutate(catalog._conn)
        catalog._conn.commit()
        steps, runs = _measure_add(catalog, "doc065.txt", _body(65))
        whole = sum(steps.values())
    return whole, _doc_insert_steps(steps), steps, runs


def _rebuild_documents_without_unique(conn) -> None:
    """The same 64 rows in a `documents` table with NO `UNIQUE(path, version)`.

    SQLite will not DROP the auto-index a UNIQUE constraint owns, so the only way to
    measure what that index costs the INSERT is to build the table without it. Every
    other column, default and the two named indexes stay exactly as they are, so the
    difference is the constraint and nothing else.
    """
    conn.execute(
        "CREATE TABLE documents_nu ("
        " doc_id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " path TEXT NOT NULL, version INTEGER NOT NULL,"
        " deleted INTEGER NOT NULL DEFAULT 0, superseded INTEGER NOT NULL DEFAULT 0,"
        " blob_sha256 TEXT NOT NULL, title TEXT,"
        " metadata TEXT NOT NULL DEFAULT '{}', added_at TEXT NOT NULL,"
        " tokenizer TEXT NOT NULL DEFAULT 'unicode61', canonicalizer_version TEXT,"
        " canonical_bytes INTEGER NOT NULL DEFAULT 0,"
        " stored_bytes INTEGER NOT NULL DEFAULT 0)"
    )
    conn.execute("INSERT INTO documents_nu SELECT * FROM documents")
    conn.execute("DROP TABLE documents")
    conn.execute("ALTER TABLE documents_nu RENAME TO documents")
    conn.execute("CREATE INDEX IF NOT EXISTS documents_path ON documents(path)")
    conn.execute("CREATE INDEX IF NOT EXISTS documents_live ON documents(deleted, superseded)")


def test_the_documents_insert_pays_most_for_its_unique_index(tmp_path: pathlib.Path) -> None:
    """Which of the three indexes the `documents` INSERT maintains costs the most.

    The row named this as the next honest increment: measure before changing any index.
    Measured in one `add()` at 65 documents, the `documents` INSERT is **76 VM steps** of
    the 1,355 attributed (5.6 %), and the four ways of taking an index away say what each
    one costs the statement:

    * the `UNIQUE(path, version)` auto-index — the table rebuilt without the constraint:
      the INSERT falls 76 -> 62, so **14 of 76 steps (18.4 %)** are that one index, the
      largest of the three and more than the other two together;
    * `documents_live` dropped: 76 -> 72 (**4 steps**);
    * `documents_path` dropped: 76 -> 73 (**3 steps**);
    * both named indexes dropped: 76 -> 67 (9 steps).

    And the answer to "so which one can go?" is **none of them**: taking any one away
    makes the WHOLE `add()` more expensive, not cheaper — 1,355 becomes 1,364 (no UNIQUE),
    1,370 (both named), 1,375 (`documents_live`), 1,376 (`documents_path`). Each index is
    read by statements that run beside the insert (the `MAX(version)` lookup, the supersede
    SELECT and the `doc_gram_gap` reconcile walk), and the ~20 steps each saves there are
    more than the 3-14 it costs the insert. So nothing was changed: the cost is pinned.

    The bands are wide enough to survive a different SQLite build (the existing tests in
    this file pin the same way) and narrow enough that an index appearing, disappearing or
    changing its columns turns this red.
    """
    base_whole, base_insert, _, base_runs = _measure_after(tmp_path / "base", lambda c: None)
    doc_family = next(iter(base_runs))
    assert base_runs[doc_family] == 1, (
        f"one add() ran the documents INSERT {base_runs[doc_family]} times, not once"
    )
    assert 65 <= base_insert <= 90, (
        f"the documents INSERT costs {base_insert} VM steps in one add() at 65 documents,"
        " not ~76 — the statement or the documents table changed shape; re-measure"
    )
    assert 1_250 <= base_whole <= 1_450, (
        f"one add() at 65 documents costs {base_whole} VM steps, not ~1,355 — the write"
        " path changed; re-measure and update the row's number"
    )

    no_unique_whole, no_unique, _, _ = _measure_after(
        tmp_path / "no-unique", _rebuild_documents_without_unique
    )
    drop_path_whole, drop_path, _, _ = _measure_after(
        tmp_path / "no-path", lambda c: c.execute("DROP INDEX documents_path")
    )
    drop_live_whole, drop_live, _, _ = _measure_after(
        tmp_path / "no-live", lambda c: c.execute("DROP INDEX documents_live")
    )
    drop_both_whole, drop_both, _, _ = _measure_after(
        tmp_path / "no-both",
        lambda c: (
            c.execute("DROP INDEX documents_path"),
            c.execute("DROP INDEX documents_live"),
        ),
    )

    unique_cost = base_insert - no_unique
    path_cost = base_insert - drop_path
    live_cost = base_insert - drop_live
    both_cost = base_insert - drop_both

    assert unique_cost > 0 and path_cost > 0 and live_cost > 0, (
        "an index the INSERT maintains cost it nothing:"
        f" unique {unique_cost}, documents_path {path_cost}, documents_live {live_cost}"
    )
    assert 8 <= unique_cost <= 20, (
        f"the UNIQUE(path, version) auto-index costs the INSERT {unique_cost} VM steps,"
        " not ~14 — the documents table's constraints changed shape"
    )
    assert unique_cost > path_cost and unique_cost > live_cost, (
        f"the UNIQUE auto-index ({unique_cost} steps) is no longer the most expensive of"
        f" the three — documents_path {path_cost}, documents_live {live_cost}"
    )
    assert both_cost >= max(path_cost, live_cost), (
        f"dropping both named indexes saves {both_cost} steps of the INSERT, less than"
        f" the larger of them alone ({max(path_cost, live_cost)}) — the probe is not"
        " measuring what it says"
    )

    # The point of the measurement: none of the three can go. Taking one away costs the
    # rest of `add()` more than it saves the INSERT.
    for label, whole in (
        ("the UNIQUE constraint", no_unique_whole),
        ("documents_path", drop_path_whole),
        ("documents_live", drop_live_whole),
        ("both named indexes", drop_both_whole),
    ):
        assert whole > base_whole, (
            f"without {label} one add() is {whole} VM steps against {base_whole} —"
            " dropping it would now be a saving; re-measure before changing the schema"
        )


def test_the_unique_index_cannot_be_dropped_which_is_why_the_probe_rebuilds(
    tmp_path: pathlib.Path,
) -> None:
    """The fixture's premise, run: SQLite refuses to drop a UNIQUE constraint's index.

    `DROP INDEX documents_path` and `DROP INDEX documents_live` are ordinary statements,
    but `sqlite_autoindex_documents_1` is owned by the constraint and answers
    "index associated with UNIQUE or PRIMARY KEY constraint cannot be dropped". So the
    UNIQUE measurement is a rebuilt table — and this pins that the rebuilt table really
    has no auto-index and no longer refuses a duplicate (path, version), or the 14-step
    difference above would be measuring something else.
    """
    with _catalog_at_64(tmp_path / "db") as catalog:
        conn = catalog._conn
        auto = [
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name ="
                " 'documents'"
            )
        ]
        assert "sqlite_autoindex_documents_1" in auto, (
            f"the documents table no longer carries its UNIQUE(path, version) auto-index:"
            f" {auto}"
        )
        for name in DOCUMENTS_INDEXES:
            assert name in auto, f"{name} is missing from the documents table: {auto}"

        with pytest.raises(sqlite3.OperationalError) as refused:
            conn.execute("DROP INDEX sqlite_autoindex_documents_1")
        assert "cannot be dropped" in str(refused.value), (
            f"SQLite refused the drop for another reason: {refused.value}"
        )

        _rebuild_documents_without_unique(conn)
        rebuilt = [
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name ="
                " 'documents'"
            )
        ]
        assert "sqlite_autoindex_documents_1" not in rebuilt, (
            f"the rebuilt table still carries the auto-index: {rebuilt}"
        )
        assert sorted(rebuilt) == sorted(DOCUMENTS_INDEXES), (
            f"the rebuilt table's indexes are {rebuilt}, not exactly the two named ones —"
            " the UNIQUE measurement would not be isolating the constraint"
        )
        rows = conn.execute("SELECT COUNT(*) AS n FROM documents").fetchone()["n"]
        assert rows == FIXTURE_DOCS, (
            f"the rebuild kept {rows} of the {FIXTURE_DOCS} document rows"
        )
        # The constraint is gone: the same (path, version) can now be inserted twice.
        conn.execute(
            "INSERT INTO documents(path, version, blob_sha256, added_at)"
            " VALUES ('doc001.txt', 1, 'x', 'now')"
        )

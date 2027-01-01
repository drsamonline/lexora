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
"""

from __future__ import annotations

import collections
import math
import pathlib
import re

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

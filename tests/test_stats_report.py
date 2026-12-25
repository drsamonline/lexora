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
from lexora.catalog import STATS_DOCUMENT_PASS_SQL, Catalog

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
    assert any("LEFT-JOIN" in detail for detail in plan), (
        f"the pass no longer joins `blobs`: {plan}"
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

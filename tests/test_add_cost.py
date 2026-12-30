"""The write path, measured: what one `add()` costs at 65 documents, and where it goes.

Row 7's note (2026-12-30) closes the READ path and names the next honest increment:
"measure what an `add()` of a new document costs at 65 documents and name the largest
single statement in it before changing anything."

Measured here with SQLite's own instrument — a progress handler at granularity 1, the
same one the read-path tests use — and attributed per statement through the trace
callback: one `add()` of a new trigram document at 65 documents costs **1,496 VM
steps**, of which **1,473** fall inside a traced statement. **1,127 of them — 76.5% —
are the 49 executions of `INSERT OR IGNORE INTO doc_grams(gram, doc_id) VALUES (?, ?)`,
one per distinct gram** (`_grams_insert`, an `executemany` over the document's grams).
The next largest is the `documents` INSERT at 76 steps (5.2%), then the two `meta`
counter updates at 24 each (1.6%), then the FTS block writes at 42 for three rows.

Nothing is changed by this file: the loop is the named target, and changing it is its own
increment. These tests hold the measurement — the total, the share, and the statement —
so the claim cannot decay silently, and go red if the gram loop stops being the largest.
"""

from __future__ import annotations

import collections
import pathlib
import re

from lexora.catalog import Catalog

# The statement the gram loop runs, exactly as `_grams_insert` writes it.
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


def test_add_at_65_documents_spends_three_quarters_of_its_steps_in_the_gram_loop(
    tmp_path: pathlib.Path,
) -> None:
    """The largest single statement in one `add()` is the per-gram doc_grams insert.

    The total is pinned, the share is pinned, and the statement is named by its text so a
    different statement taking the top spot turns this red rather than passing quietly.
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
    assert 1_400 <= whole <= 1_600, (
        f"one add() at 65 documents costs {whole} VM steps, not ~1,496 — the write path"
        " changed; re-measure and update the row's number"
    )

    gram_steps = steps[gram]
    share = gram_steps / attributed
    assert share > 0.70, (
        f"the doc_grams insert is now {share:.1%} of one add() ({gram_steps} of"
        f" {attributed} VM steps), not ~76.5% — the largest single statement moved"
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


def test_the_gram_loop_runs_one_statement_per_distinct_gram(
    tmp_path: pathlib.Path,
) -> None:
    """Why it is the largest: one `executemany` row is one statement execution.

    The document's grams are counted from the catalog's own `_grams()` so the expectation
    cannot drift from the code that produces them; the trace must show exactly that many
    executions of the insert, each costing ~23 VM steps.
    """
    with _catalog_at_64(tmp_path) as catalog:
        expected_grams = (
            catalog._grams("doc066.txt") | catalog._grams(_body(66).decode("utf-8"))
        )
        steps, runs = _measure_add(catalog, "doc066.txt", _body(66))

    gram = next((s for s in steps if s.startswith(GRAM_INSERT)), None)
    assert gram is not None, "the doc_grams insert is not in the trace of one add()"

    assert runs[gram] == len(expected_grams), (
        f"the gram loop ran {runs[gram]} statements for {len(expected_grams)} distinct"
        " grams — it is no longer one statement per gram"
    )
    assert len(expected_grams) > 20, (
        f"the fixture document carries only {len(expected_grams)} grams — too small to"
        " say anything about the loop's cost"
    )
    per_statement = steps[gram] / runs[gram]
    assert 10 <= per_statement <= 40, (
        f"each doc_grams insert costs {per_statement:.1f} VM steps, not ~23 — the table or"
        " its indexes changed shape"
    )

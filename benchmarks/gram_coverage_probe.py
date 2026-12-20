"""Should the gram index RECORD which documents it does not hold, or keep re-deriving it?

`_gram_uncovered()` answers one question before every short query: which live trigram
documents hold no gram at all? It is a set difference between `documents` and
`doc_grams(doc_id)`, and no index answers a difference — so the walk is the corpus, at
~15 SQLite VM steps per live document (measured 2026-12-18, `results-gram-index.json` →
`uncovered.steps_per_live_document`).

This probe measures the alternative the WORKLIST row named, in the same instrument the
lookup half uses (a progress handler at granularity 1, so `vm_steps` is SQLite's own work):

* **derived** — `GRAMS_UNCOVERED_ROWS_SQL`, the statement that ships: walk every live
  document and ask `NOT EXISTS (SELECT 1 FROM doc_grams WHERE doc_id = d.doc_id)`.
* **recorded** — a `doc_gram_gap(doc_id)` table holding the *exception set*: the documents
  the index does not hold. The read seeks the gap and probes `documents` per row found, so
  it is bounded by the number of uncovered documents, not by the corpus.
* **the price of recording** — `GAP_RECONCILE_SQL`, one statement run per document write,
  which reconciles that document's gap row *from the truth* (live-trigram and no grams)
  rather than toggling it. Reconciling from the truth is why a stale row cannot survive a
  write path that remembers to call it, and why the failure that remains is a *missed*
  write path rather than a wrong rule.

The two arms must return the same documents in every state a catalog can be in, so the
probe checks that as well as timing it — an exception set that disagrees with the truth is
a silent wrong answer, which is exactly the failure the ADR has to price.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from gram_index_probe import (  # noqa: E402  (path insertion must come first)
    LOOKUP_FILLER_BODY,
    LOOKUP_TARGET_BODY,
    UNCOVERED_WALK_SIZES,
    _measure_sql,
)

#: The candidate's storage: one row per live trigram document the gram index does not hold.
#: Keyed by `doc_id` alone because every read is "give me the documents in here", and the
#: set is expected to be empty — the ordinary catalog has no uncovered document at all.
GAP_SCHEMA = "CREATE TABLE IF NOT EXISTS doc_gram_gap (doc_id INTEGER PRIMARY KEY)"

#: The one statement a document write runs, in place of toggling a flag. It reconciles the
#: document's gap row FROM THE TRUTH: in the set exactly when the document is live and
#: trigram-tokenised and holds no gram. A document that is deleted, superseded, retokenised
#: or indexed therefore leaves the set through the same statement that put it there.
GAP_RECONCILE_SQL = (
    "INSERT OR IGNORE INTO doc_gram_gap(doc_id) SELECT d.doc_id"
    " FROM documents d JOIN blobs b ON b.sha256 = d.blob_sha256"
    " WHERE d.deleted = 0 AND d.superseded = 0 AND d.tokenizer = 'trigram'"
    " AND d.doc_id = ?"
    " AND NOT EXISTS (SELECT 1 FROM doc_grams g WHERE g.doc_id = d.doc_id)"
)

#: And the half the insert cannot do: a document that is NO LONGER in the set's meaning has
#: to leave it. Two statements, in this order, is the whole maintenance contract — the
#: clear is unconditional so a document that is gone cannot leave a row behind.
GAP_CLEAR_SQL = "DELETE FROM doc_gram_gap WHERE doc_id = ?"

#: The recorded read. `CROSS JOIN` pins the loop order to the gap table (a planner hint, the
#: same device `GRAMS_LOOKUP_SQL` uses): the gap is expected to be empty, so the seek must
#: not be turned into a scan of `documents` by a planner that prefers the bigger table first.
GAP_READ_SQL = (
    "SELECT d.doc_id, d.path, d.title, d.blob_sha256, b.archive_rel"
    " FROM doc_gram_gap g CROSS JOIN documents d"
    " JOIN blobs b ON b.sha256 = d.blob_sha256"
    " WHERE d.doc_id = g.doc_id AND d.deleted = 0 AND d.superseded = 0"
    " AND d.tokenizer = 'trigram'"
    " ORDER BY d.doc_id LIMIT ?"
)


def reconcile(conn: sqlite3.Connection, doc_id: int) -> None:
    """What a document write would run: clear, then re-derive this document's gap row."""
    conn.execute(GAP_CLEAR_SQL, (doc_id,))
    conn.execute(GAP_RECONCILE_SQL, (doc_id,))


def _derived_ids(conn: sqlite3.Connection, limit: int) -> list[int]:
    from lexora.catalog import GRAMS_UNCOVERED_ROWS_SQL

    return [row["doc_id"] for row in conn.execute(GRAMS_UNCOVERED_ROWS_SQL, (limit,))]


def _recorded_ids(conn: sqlite3.Connection, limit: int) -> list[int]:
    return [row["doc_id"] for row in conn.execute(GAP_READ_SQL, (limit,))]


def _measure_add(catalog) -> int:
    """The VM steps one whole `add()` spends — the write the reconcile rides on."""
    ticks = [0]

    def count() -> int:
        ticks[0] += 1
        return 0

    catalog._conn.set_progress_handler(count, 1)
    try:
        catalog.add("cost-probe.txt", b"a document written to price the write\n",
                    title="Cost probe", tokenizer="trigram")
    finally:
        catalog._conn.set_progress_handler(None, 0)
    return ticks[0]


def measure_coverage_arms(root: pathlib.Path | None = None) -> dict:
    """Both arms at the three corpus sizes the short query is already measured at.

    Per size: the derived walk and the recorded seek in the *covered* catalog (the ordinary
    state, where the recorded read finds nothing), both arms with exactly one document
    uncovered (the state the whole mechanism exists for), and the reconcile cost a single
    document write pays. Then the four states the two arms must agree in.
    """
    from lexora.catalog import SHORT_QUERY_SCAN_LIMIT, Catalog

    rows_limit = SHORT_QUERY_SCAN_LIMIT + 1
    sizes: dict[str, dict] = {}

    for fillers in UNCOVERED_WALK_SIZES:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(root or tmp) / f"coverage-{fillers}"
            catalog = Catalog(base / "db", create=True)
            try:
                catalog.add("target.txt", LOOKUP_TARGET_BODY.encode(), title="Target",
                            tokenizer="trigram")
                for i in range(fillers):
                    catalog.add(f"filler-{i}.txt",
                                (LOOKUP_FILLER_BODY.format(i=i) * 3).encode(),
                                title=f"Filler {i}", tokenizer="trigram")
                conn = catalog._conn
                conn.execute(GAP_SCHEMA)
                # The catalog as built: every live trigram document holds grams, so the
                # exception set is empty and both arms must say so.
                for row in conn.execute(
                    "SELECT doc_id FROM documents WHERE deleted = 0 AND superseded = 0"
                ).fetchall():
                    reconcile(conn, row["doc_id"])
                live = conn.execute(
                    "SELECT COUNT(*) FROM documents WHERE deleted = 0 AND superseded = 0"
                ).fetchone()[0]
                gram_rows = conn.execute("SELECT COUNT(*) FROM doc_grams").fetchone()[0]

                covered = {
                    "derived": _measure_sql(conn, _derived_sql(), (rows_limit,)),
                    "recorded": _measure_sql(conn, GAP_READ_SQL, (rows_limit,)),
                    "agree": _derived_ids(conn, rows_limit) == _recorded_ids(conn, rows_limit),
                }

                victim = conn.execute(
                    "SELECT doc_id FROM documents WHERE path = 'filler-0.txt'"
                ).fetchone()[0]
                catalog._grams_delete(victim)
                reconcile(conn, victim)
                one_uncovered = {
                    "derived": _measure_sql(conn, _derived_sql(), (rows_limit,)),
                    "recorded": _measure_sql(conn, GAP_READ_SQL, (rows_limit,)),
                    "agree": _derived_ids(conn, rows_limit) == _recorded_ids(conn, rows_limit),
                    "rows": len(_recorded_ids(conn, rows_limit)),
                }

                # What one document write pays to keep the set true.
                write_cost = {
                    "clear_vm_steps": _measure_sql(conn, GAP_CLEAR_SQL, (victim,))["vm_steps"],
                    "reconcile_vm_steps": _measure_sql(
                        conn, GAP_RECONCILE_SQL, (victim,)
                    )["vm_steps"],
                    "reconcile_plan": _measure_sql(
                        conn, GAP_RECONCILE_SQL, (victim,)
                    )["plan"],
                }
                write_cost["per_write_vm_steps"] = (
                    write_cost["clear_vm_steps"] + write_cost["reconcile_vm_steps"]
                )

                # The four states the two arms must agree in. A disagreement here is a
                # silent wrong answer, not a slow query.
                states: dict[str, dict] = {
                    "covered": {"derived": [], "recorded": [], "agree": True},
                    "one_uncovered": {
                        "derived": _derived_ids(conn, rows_limit),
                        "recorded": _recorded_ids(conn, rows_limit),
                        "agree": _derived_ids(conn, rows_limit) == _recorded_ids(conn, rows_limit),
                    },
                }

                # (3) the uncovered document is deleted outright: the gap row must go with it.
                catalog.delete("filler-0.txt")
                gone = conn.execute(
                    "SELECT doc_id FROM documents WHERE path = 'filler-0.txt'"
                ).fetchone()[0]
                reconcile(conn, gone)
                states["uncovered_then_deleted"] = {
                    "derived": _derived_ids(conn, rows_limit),
                    "recorded": _recorded_ids(conn, rows_limit),
                    "agree": _derived_ids(conn, rows_limit) == _recorded_ids(conn, rows_limit),
                    "gap_rows": conn.execute(
                        "SELECT COUNT(*) FROM doc_gram_gap"
                    ).fetchone()[0],
                }

                # (4) a document the trigram index never held at all (ADR-0024: a
                # unicode61 document is the prose index's job) must be reported by neither.
                catalog.add("prose.txt", b"prose tokenised by unicode61, no grams here\n",
                            title="Prose")
                prose = conn.execute(
                    "SELECT doc_id FROM documents WHERE path = 'prose.txt'"
                ).fetchone()[0]
                reconcile(conn, prose)
                states["non_trigram_document"] = {
                    "derived": _derived_ids(conn, rows_limit),
                    "recorded": _recorded_ids(conn, rows_limit),
                    "agree": _derived_ids(conn, rows_limit) == _recorded_ids(conn, rows_limit),
                }

                # What the write ALREADY pays, measured by counting the whole `add()` rather
                # than by timing one statement of it: the reconcile is only worth its price
                # if that price is small against the work the write was doing anyway.
                write_cost["existing_write_vm_steps"] = _measure_add(catalog)
                write_cost["reconcile_percent_of_existing_write"] = round(
                    100.0 * write_cost["per_write_vm_steps"]
                    / max(write_cost["existing_write_vm_steps"], 1),
                    1
                )

                sizes[str(fillers)] = {
                    "live_documents": live,
                    "grams_in_table": gram_rows,
                    "covered": covered,
                    "one_uncovered": one_uncovered,
                    "write_cost": write_cost,
                    "states": states,
                }
            finally:
                catalog.close()

    first, last = (sizes[str(n)] for n in (UNCOVERED_WALK_SIZES[0], UNCOVERED_WALK_SIZES[-1]))
    corpus_ratio = last["live_documents"] / max(first["live_documents"], 1)
    derived_ratio = last["covered"]["derived"]["vm_steps"] / max(
        first["covered"]["derived"]["vm_steps"], 1
    )
    recorded_ratio = last["covered"]["recorded"]["vm_steps"] / max(
        first["covered"]["recorded"]["vm_steps"], 1
    )
    all_agree = all(
        state["agree"]
        for size in sizes.values()
        for state in size["states"].values()
    ) and all(
        size[arm]["agree"] for size in sizes.values() for arm in ("covered", "one_uncovered")
    )
    return {
        "sizes": sizes,
        "corpus_ratio": round(corpus_ratio, 2),
        "derived_ratio": round(derived_ratio, 2),
        "recorded_ratio": round(recorded_ratio, 2),
        "steps_per_live_document_derived": round(
            last["covered"]["derived"]["vm_steps"] / max(last["live_documents"], 1), 2
        ),
        "recorded_vm_steps_at_both_ends": [
            first["covered"]["recorded"]["vm_steps"],
            last["covered"]["recorded"]["vm_steps"],
        ],
        "derived_vm_steps_at_both_ends": [
            first["covered"]["derived"]["vm_steps"],
            last["covered"]["derived"]["vm_steps"],
        ],
        "the_derived_walk_is_bounded_by_the_corpus": derived_ratio > 3,
        "the_recorded_read_is_not": recorded_ratio < 1.5,
        "the_two_arms_agree_in_every_state": all_agree,
        "note": (
            "vm_steps is SQLite's own work for the statement, counted by a progress handler "
            "at granularity 1, the same instrument the lookup half uses. 'covered' is the "
            "ordinary catalog (gap empty); 'one_uncovered' drops one document's grams, which "
            "is the state the mechanism exists to find. write_cost is what ONE document write "
            "pays to keep the exception set true (clear + reconcile, both statements shipped "
            "by this probe, not by the catalog)."
        ),
    }


def _derived_sql() -> str:
    """The statement that ships, imported rather than copied — a copy would stay green."""
    from lexora.catalog import GRAMS_UNCOVERED_ROWS_SQL

    return GRAMS_UNCOVERED_ROWS_SQL


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=pathlib.Path, default=None)
    args = ap.parse_args(argv)

    arms = measure_coverage_arms()
    results = {
        "probe": "gram_coverage_probe",
        "question": (
            "should the gram index record the documents it does not hold, or keep deriving "
            "them by walking the corpus on every short query?"
        ),
        "measured": "2026-12-20",
        "coverage": arms,
    }

    print("=== derived vs recorded: which documents the gram index does not hold ===")
    for size in arms["sizes"].values():
        cov = size["covered"]
        one = size["one_uncovered"]
        w = size["write_cost"]
        print(f"  {size['live_documents']:3d} live docs · {size['grams_in_table']:6,} gram rows · "
              f"derived {cov['derived']['vm_steps']:5d} steps ({cov['derived']['plan']}) · "
              f"recorded {cov['recorded']['vm_steps']:3d} steps · "
              f"1 uncovered → derived {one['derived']['vm_steps']:5d} / "
              f"recorded {one['recorded']['vm_steps']:3d} · write {w['per_write_vm_steps']:3d} steps")
    print(f"  corpus ×{arms['corpus_ratio']} · derived ×{arms['derived_ratio']} · "
          f"recorded ×{arms['recorded_ratio']} · "
          f"{arms['steps_per_live_document_derived']} steps/live doc (derived)")
    print(f"  the two arms agree in every state: {arms['the_two_arms_agree_in_every_state']}")

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
        print(f"\nwritten: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

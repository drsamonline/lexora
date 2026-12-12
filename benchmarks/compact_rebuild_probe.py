#!/usr/bin/env python3
"""P3.9 — is `compact()`'s index rebuild a REQUIREMENT or a REPAIR?

The question this probe exists to settle, in the words of the work item that named it:

    `add()` already calls `_unindex` on every superseded version and `delete()` on every
    tombstone, so the FTS rows of the dead documents may already be gone, and the
    drop-and-recreate may be repair rather than requirement. Measure that — does the index
    answer the same before and after a compaction whose rebuild is skipped?

What the rebuild **costs** is measured here too, in the same run: one verified blob read per
live document, because a rebuild re-decodes the whole live corpus to repair two rows.
(`benchmarks/results-compact.json` used to be cited for that figure. It is produced by
PR #73, which is still open, so there is no such file in the tree to read — the figure is
now measured here instead of quoted: `blob_decodes` per scenario, and the healthy path's
count is zero.) This probe answers the other half, and it is
a different question: **what would skipping it change?** A cost figure alone cannot justify a
change; a correctness measurement can.

Three scenarios, because `_unindex` is best-effort and the failure path is the one that matters:

===========================  ==================================================================
`supersede`                  add v1 then v2 of one path — v1 is unindexed inside `add()`
`delete`                     add then `delete()` — unindexed inside `delete()`
`blob_lost_then_delete`      the blob is removed out-of-band BEFORE the delete, so
                             `_unindex` cannot read the text back and its FTS row survives
===========================  ==================================================================

For each scenario it records the FTS rows that still belong to a dead document, the answers to
a fixed query set, and the same two things again after (a) a compaction whose rebuild is
skipped and (b) a compaction whose rebuild runs.

Two facts decide the question, and neither is the row count:

* **the join.** `search()` filters `d.deleted = 0 AND d.superseded = 0` after the FTS lookup, so
  a stale posting cannot be returned — it can only be *scanned*.
* **`AUTOINCREMENT`.** `documents.doc_id` is never reused, so a stale FTS rowid can never be
  adopted by a later live document and answer a query that document does not match. Without
  that, "the join saves us" would be luck rather than a property.

    python benchmarks/compact_rebuild_probe.py --out benchmarks/results-compact-rebuild.json

**The probe now also measures `compact()` AS SHIPPED, with nothing monkeypatched.** The
counterfactual below (skip the rebuild, compare the answers) is what justified making the
rebuild conditional; `measure_shipped()` is what checks that the shipped policy actually
does it — healthy scenarios must report `index_rebuilt: false` and pay no blob decode, the
lost-blob scenario must report `true`, and `verify=True` must rebuild even a healthy store.
Until this existed the probe simulated the skip it was measuring, so a `compact()` that had
gone back to always rebuilding would have left the artifact looking identical.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import platform
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))

from lexora.catalog import FTS_TABLES, GRAMS_DELETE_SQL, Catalog  # noqa: E402

#: Text that names the thing it is for, so a wrong answer is visible in the artifact rather
#: than only in an assertion. Every dead document contains "zebra"; no live document does.
LIVE_BODY = ("the yak grazes quietly on the ridge and the wind carries the bell "
             "across the valley ") * 20
DEAD_BODY = ("a lonely zebra stands at the water and the heron waits beside it "
             "until the light goes ") * 20

QUERIES = ("zebra", "yak", "heron", "ridge")

SCENARIOS = ("supersede", "delete", "blob_lost_then_delete")

#: The corpus sizes the gram walk is measured at. Two, not one: a cost that grows with the
#: CORPUS can only be seen against a second corpus, and one number on its own cannot say
#: whether it is bounded by the document or by the table.
GRAM_WALK_SIZES = (2, 16)
GRAM_TARGET_BODY = ("hello world target document body text here ") * 5
GRAM_FILLER_BODY = "filler {i} alpha beta gamma delta epsilon zeta eta theta "


def measure_grams_walk(root: pathlib.Path | None = None) -> dict:
    """Is `_grams_delete`'s walk bounded by the document, or by the whole table?

    `doc_grams` is keyed gram-first (`WITHOUT ROWID`, `PRIMARY KEY (gram, doc_id)`), which
    is right for every query and wrong for the one write that filters on `doc_id`. PR #73
    named the call; nothing had measured it. This builds the same target document beside
    two corpora, 2 and 16 fillers, and records for each:

    * `grams_in_table` — every row the table holds, so the corpus size is visible;
    * `target_grams` — the rows the deleted document owns, which is the bound the walk
      SHOULD have;
    * `plan` — what SQLite says it will do, `SCAN doc_grams` or `SEARCH ... USING INDEX`;
    * `vm_steps` — SQLite VM steps the statement spends, counted by a progress handler.
      Deterministic for one statement over one database, so it can be compared rather
      than averaged, and it is the same figure whether the box is busy or idle.

The statement is run inside a savepoint that is rolled back, so the measurement does not
change what is measured, and it is the shipped statement (`GRAMS_DELETE_SQL`) rather than a
copy of it. A measurement that cannot go red is not evidence: the test that reads this
artifact asserts the walk stays proportional to the document's own grams, and dropping the
index turns it red.
    """
    sizes: dict[str, dict] = {}
    for fillers in GRAM_WALK_SIZES:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(root or tmp) / f"fillers-{fillers}"
            catalog = Catalog(base / "db", create=True)
            try:
                catalog.add("target.txt", GRAM_TARGET_BODY.encode(), title="Target",
                            tokenizer="trigram")
                target_id = catalog._conn.execute(
                    "SELECT doc_id FROM documents WHERE path = 'target.txt'"
                ).fetchone()[0]
                for i in range(fillers):
                    catalog.add(f"filler-{i}.txt",
                                (GRAM_FILLER_BODY.format(i=i) * 3).encode(),
                                title=f"Filler {i}", tokenizer="trigram")
                sizes[str(fillers)] = _measure_one_grams_delete(catalog, target_id)
            finally:
                catalog.close()

    small, large = (sizes[str(n)] for n in GRAM_WALK_SIZES)
    corpus_ratio = large["grams_in_table"] / max(small["grams_in_table"], 1)
    walk_ratio = large["vm_steps"] / max(small["vm_steps"], 1)
    return {
        "sizes": sizes,
        "corpus_ratio": round(corpus_ratio, 2),
        "walk_ratio": round(walk_ratio, 2),
        "the_walk_is_bounded_by_the_document": corpus_ratio > 3 and walk_ratio < 1.5,
        "note": (
            "vm_steps is SQLite's own work for the shipped DELETE, counted by a progress "
            "handler and rolled back; the bound the walk should have is target_grams, "
            "which does not change between the two corpora"
        ),
    }


def _measure_one_grams_delete(catalog: Catalog, doc_id: int) -> dict:
    """One corpus: what the delete plans to do, and how much work it actually spends."""
    plan = " | ".join(
        str(tuple(row))
        for row in catalog._conn.execute("EXPLAIN QUERY PLAN " + GRAMS_DELETE_SQL, (doc_id,))
    )
    ticks = [0]

    def count() -> int:
        ticks[0] += 1
        return 0

    catalog._conn.set_progress_handler(count, 100)
    try:
        catalog._conn.execute("SAVEPOINT grams_walk")
        catalog._conn.execute(GRAMS_DELETE_SQL, (doc_id,))
        catalog._conn.execute("ROLLBACK TO grams_walk")
        catalog._conn.execute("RELEASE grams_walk")
    finally:
        catalog._conn.set_progress_handler(None, 0)
    return {
        "grams_in_table": catalog._conn.execute(
            "SELECT COUNT(*) FROM doc_grams"
        ).fetchone()[0],
        "target_grams": catalog._conn.execute(
            "SELECT COUNT(*) FROM doc_grams WHERE doc_id = ?", (doc_id,)
        ).fetchone()[0],
        "plan": plan,
        "vm_steps": ticks[0],
        "uses_an_index": "SEARCH" in plan and "SCAN doc_grams" not in plan,
    }


def _all_fts_rowids(catalog: Catalog) -> list[int]:
    """Every rowid in every FTS table — a contentless table still answers a rowid scan."""
    found: list[int] = []
    for table in FTS_TABLES:
        try:
            found.extend(r[0] for r in catalog._conn.execute(f"SELECT rowid FROM {table}"))
        except sqlite3.OperationalError:
            continue
    return sorted(found)


def _answers(catalog: Catalog) -> dict[str, list[str]]:
    """The index's answer to each query, as `path@version` — what a user would see."""
    return {
        q: sorted(f"{h.path}@{h.version}" for h in catalog.search(q, limit=50))
        for q in QUERIES
    }


def _build(root: pathlib.Path, scenario: str) -> tuple[Catalog, list[int], str | None]:
    """Return the catalog, the doc ids that are dead, and the unreadable blob rel (if any)."""
    catalog = Catalog(root / "db", create=True)
    catalog.add("keep.txt", LIVE_BODY.encode(), title="Keep")
    dead = catalog.add("gone.txt", DEAD_BODY.encode(), title="Gone")
    lost_rel: str | None = None

    if scenario == "supersede":
        catalog.add("gone.txt", LIVE_BODY.encode(), title="Gone, replaced")
    elif scenario == "delete":
        catalog.delete("gone.txt")
    elif scenario == "blob_lost_then_delete":
        row = catalog._conn.execute(
            "SELECT archive_rel FROM blobs WHERE sha256 = ?", (dead.blob_sha256,)
        ).fetchone()
        lost_rel = row["archive_rel"]
        (root / "db" / lost_rel).unlink()
        catalog.delete("gone.txt")
    else:  # pragma: no cover - guarded by the CLI's choices
        raise SystemExit(f"unknown scenario {scenario!r}")

    return catalog, [dead.doc_id], lost_rel


def measure(scenario: str, root: pathlib.Path | None = None) -> dict:
    """Run one scenario and return the four states it passes through."""
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(root or tmp)
        catalog, dead_ids, lost_rel = _build(base, scenario)
        try:
            before = {
                "fts_rowids": _all_fts_rowids(catalog),
                "stale_fts_rowids": [r for r in _all_fts_rowids(catalog) if r in dead_ids],
                "answers": _answers(catalog),
            }

            # (a) the change under test: compact, with the rebuild skipped
            real_rebuild = catalog._rebuild_index
            catalog._rebuild_index = lambda: {"indexed": 0, "skipped": True}
            try:
                skipped_report = catalog.compact()
            finally:
                catalog._rebuild_index = real_rebuild
            skipped = {
                "fts_rowids": _all_fts_rowids(catalog),
                "stale_fts_rowids": [r for r in _all_fts_rowids(catalog) if r in dead_ids],
                "answers": _answers(catalog),
                "report": skipped_report,
            }

            # (b) the shipped behaviour: compact, rebuild and all
            rebuilt = {"indexed": catalog._rebuild_index()["indexed"]}
            rebuilt.update({
                "fts_rowids": _all_fts_rowids(catalog),
                "stale_fts_rowids": [r for r in _all_fts_rowids(catalog) if r in dead_ids],
                "answers": _answers(catalog),
            })
        finally:
            catalog.close()

    return {
        "scenario": scenario,
        "dead_documents": len(dead_ids),
        "unreadable_blob": lost_rel,
        "before_compact": before,
        "after_compact_skipping_rebuild": skipped,
        "after_compact_with_rebuild": rebuilt,
        "answers_identical_skip_vs_before": skipped["answers"] == before["answers"],
        "answers_identical_rebuild_vs_before": rebuilt["answers"] == before["answers"],
        "answers_identical_skip_vs_rebuild": skipped["answers"] == rebuilt["answers"],
        "rebuild_removed_rows": len(skipped["stale_fts_rowids"])
        - len(rebuilt["stale_fts_rowids"]),
    }


def measure_rowid_reuse(root: pathlib.Path | None = None) -> dict:
    """Is a skipped rebuild still safe once a NEW document is added after it?

    This is the measurement that decides whether `AUTOINCREMENT` is load-bearing or
    belt-and-braces. A tombstone keeps its `doc_id` until `compact()` deletes the row, so
    the id cannot be reused while it is still in `documents` — but a compaction removes
    the row, and a compaction whose rebuild was skipped leaves the posting behind. If the
    next `add()` took that id, the stale posting would answer for a document that does not
    contain the word. It does not, because `documents.doc_id` is `AUTOINCREMENT`.
    """
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(root or tmp)
        catalog, dead_ids, _ = _build(base, "blob_lost_then_delete")
        try:
            real_rebuild = catalog._rebuild_index
            catalog._rebuild_index = lambda: {"indexed": 0, "skipped": True}
            try:
                catalog.compact()
            finally:
                catalog._rebuild_index = real_rebuild
            stale = [r for r in _all_fts_rowids(catalog) if r in dead_ids]
            fresh = catalog.add("later.txt", LIVE_BODY.encode(), title="Later")
            after = {
                "new_doc_id": fresh.doc_id,
                "stale_rowids_before_the_add": stale,
                "new_doc_id_collides_with_a_stale_rowid": fresh.doc_id in stale,
                "zebra_answer": [h.path for h in catalog.search("zebra")],
            }
        finally:
            catalog.close()
    return after


def measure_shipped(
    scenario: str, *, verify: bool = False, root: pathlib.Path | None = None
) -> dict:
    """Run `compact()` **as shipped** — no monkeypatch — and record what its report claims.

    `measure()` above is the counterfactual: it forces the rebuild off to ask what skipping
    would cost. That answers "is the rebuild required"; it cannot answer "does the shipped
    code do what the measurement says it may". A `compact()` that rebuilt unconditionally
    would produce byte-identical counterfactual results, so the policy needed its own
    measurement rather than a quotation of the old one.

    `live_documents` is recorded because it is the price: a rebuild decodes every live blob,
    so a healthy compaction that skips it decodes none of them.
    """
    with tempfile.TemporaryDirectory() as tmp:
        base = pathlib.Path(root or tmp)
        catalog, dead_ids, lost_rel = _build(base, scenario)
        try:
            live = catalog._conn.execute(
                "SELECT COUNT(*) FROM documents WHERE deleted = 0 AND superseded = 0"
            ).fetchone()[0]
            before = {
                "answers": _answers(catalog),
                "stale_fts_rowids": [r for r in _all_fts_rowids(catalog) if r in dead_ids],
            }
            # The cost of a rebuild is one verified blob read per live document. Count the
            # reads the compaction actually makes rather than quoting a figure from an
            # artifact that is not in the tree: instrument the reader, do not stub it.
            reads: list[str] = []
            real_read = Catalog._read_verified_blob

            def counting(self, sha, rel):  # noqa: ANN001 - mirrors the private signature
                reads.append(sha)
                return real_read(self, sha, rel)

            Catalog._read_verified_blob = counting
            try:
                report = catalog.compact(verify=verify)
            finally:
                Catalog._read_verified_blob = real_read
            after = {
                "answers": _answers(catalog),
                "stale_fts_rowids": [r for r in _all_fts_rowids(catalog) if r in dead_ids],
                "fts_rowids": _all_fts_rowids(catalog),
            }
        finally:
            catalog.close()

    return {
        "scenario": scenario,
        "verify": verify,
        "dead_documents": len(dead_ids),
        "live_documents": live,
        "unreadable_blob": lost_rel,
        "stale_postings_before_compact": len(before["stale_fts_rowids"]),
        "stale_postings_after_compact": len(after["stale_fts_rowids"]),
        "answers_identical_to_before": after["answers"] == before["answers"],
        "index_rebuilt": report["index_rebuilt"],
        "blobs_verified": report["blobs_verified"],
        "blob_decodes": len(reads),
        "report": report,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=pathlib.Path,
                        default=pathlib.Path("benchmarks/results-compact-rebuild.json"))
    args = parser.parse_args(argv)

    scenarios = {name: measure(name) for name in SCENARIOS}
    shipped = {name: measure_shipped(name) for name in SCENARIOS}
    shipped_verify = {name: measure_shipped(name, verify=True) for name in SCENARIOS}
    grams_walk = measure_grams_walk()
    payload = {
        "probe": "compact_rebuild_probe",
        "question": "is compact()'s index rebuild a requirement or a repair?",
        "method": (
            "build a catalog, tombstone documents, then compare the index's answers to a "
            "fixed query set before compaction, after a compaction whose rebuild is "
            "skipped, and after a compaction whose rebuild runs; then run compact() as "
            "shipped, with nothing monkeypatched, and record what its report says it did"
        ),
        "environment": {
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "platform": platform.platform(),
        },
        "queries": list(QUERIES),
        "scenarios": scenarios,
        "shipped": shipped,
        "shipped_with_verify": shipped_verify,
        "rowid_reuse_after_a_skipped_rebuild": measure_rowid_reuse(),
        "grams_walk": grams_walk,
        "conclusion": {
            "answers_change_when_the_rebuild_is_skipped": any(
                not s["answers_identical_skip_vs_before"] for s in scenarios.values()
            ),
            "stale_rows_survive_when_unindex_cannot_read_the_blob": [
                name for name, s in scenarios.items()
                if s["after_compact_skipping_rebuild"]["stale_fts_rowids"]
            ],
            "note": (
                "search() joins on live rows and documents.doc_id is AUTOINCREMENT, so a "
                "stale posting is unobservable in an answer; it is only scanned, and only "
                "the rebuild reclaims its bytes"
            ),
            "shipped_index_rebuilt": {
                name: s["index_rebuilt"] for name, s in shipped.items()
            },
            "shipped_answers_change": any(
                not s["answers_identical_to_before"] for s in shipped.values()
            ),
            "shipped_leaves_a_stale_posting": [
                name for name, s in shipped.items() if s["stale_postings_after_compact"]
            ],
            "the_shipped_policy_matches_the_measurement": all(
                shipped[name]["index_rebuilt"]
                == bool(scenarios[name]["after_compact_skipping_rebuild"]["stale_fts_rowids"])
                for name in SCENARIOS
            ),
            "verify_rebuilds_every_scenario": all(
                s["index_rebuilt"] for s in shipped_verify.values()
            ),
            "grams_walk_is_bounded_by_the_document": grams_walk[
                "the_walk_is_bounded_by_the_document"
            ],
        },
    }
    args.out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload["conclusion"], indent=2))
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

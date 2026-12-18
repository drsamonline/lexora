#!/usr/bin/env python3
"""P3.8 — where does the `doc_grams` table's cost actually go, and what would packing buy?

The claim this probe exists to settle: the short-query gram index costs **~5x the stored
payload**, which was measured once, on an ad-hoc generator that was never committed. A number in
a CHANGELOG with no artifact behind it is exactly what this project's own rule forbids, so the
first job here is to make the claim reproducible; the second is to find out whether packing it is
worth a schema change at all.

It measures five layouts over identical data, in one SQLite file, and reports bytes from
`dbstat` rather than from arithmetic:

======================  ==========================================================================
`a_current`             `(gram TEXT, doc_id)` WITHOUT ROWID — what ships today
`b_hash32`              `(crc32(gram), doc_id)` — the obvious packing
`c_hash4`               the same hash stored as a 4-byte BLOB (integer-sorted, compact)
`d_posting32`           `crc32(gram) -> packed doc ids` — an inverted index, one row per gram
`e_posting_text`        `gram TEXT -> packed doc ids` — inverted, exact, no hashing
======================  ==========================================================================

A sixth measurement settles a different claim: ADR-0028 adds `doc_grams_by_doc` so a delete is
bounded by the document, and says only that "the index costs space". `measure_index_cost()` puts
a number on that sentence — `doc_grams` bytes with and without the index, and the index as a
percent of the table it accelerates.

Two numbers decide the question and neither is size alone:

* **collisions** — how many distinct grams collapse under a 32-bit hash. That is the exactness
  price of packing: a colliding query must be verified against the document, or it will return
  documents that do not contain the needle.
* **bytes per stored payload** — the gram table against the zstd-compressed text it indexes,
  which is the ratio the CHANGELOG quotes.

Shapes are synthetic and labelled as such. They are chosen to separate two effects that the
single-document measurement could not: a corpus where the same bigrams recur across documents
favours an inverted index, and one document cannot.

    python benchmarks/gram_index_probe.py --out benchmarks/results-gram-index.json
"""

from __future__ import annotations

import argparse
import json
import pathlib
import random
import sqlite3
import struct
import sys
import tempfile
import zlib

# A Zipfian Chinese vocabulary, drawn from characters that actually recur in prose. The pool is
# committed with the probe so the measurement can be reproduced; the previous figure in the
# CHANGELOG came from a generator nobody kept, and could not be.
POOL = (
    "的一是了我不人在他有这个上们来到时大地为子中你说生国年着就那和要她出也得里后自以会家可下"
    "而过天去能对小多然于心学么之都好看起发当没成只如事把还用第样道想作种开美总从无情己面最"
    "女但现前些所同日手又行意动方期它头经长儿回位分爱老因很给名法间斯知世什两次使身者被高已"
    "亲其进此话常与活正感"
)

SHAPES = (
    # (label, documents, characters per document)
    ("one-document-20k", 1, 20_000),
    ("small-corpus-50x4k", 50, 4_000),
    ("recurring-bigrams-500x400", 500, 400),
)

VARIANTS = ("a_current", "b_hash32", "c_hash4", "d_posting32", "e_posting_text")


def zipf_text(chars: int, seed: int) -> str:
    rng = random.Random(seed)
    weights = [1.0 / (i + 1) for i in range(len(POOL))]
    return "".join(rng.choices(POOL, weights=weights, k=chars))


def grams_of(text: str) -> set[str]:
    """The catalog's own definition: every unigram and bigram of the case-folded text."""
    folded = text.casefold()
    grams = set(folded)
    grams.update(folded[i:i + 2] for i in range(len(folded) - 1))
    return grams


def _pack(docs: set[int]) -> bytes:
    return b"".join(struct.pack("<I", d) for d in sorted(docs))


def _table_bytes(conn: sqlite3.Connection, table: str) -> int:
    """Real page usage, not a formula. dbstat is compiled into CPython's sqlite3 on Debian."""
    row = conn.execute("SELECT SUM(pgsize) FROM dbstat WHERE name=?", (table,)).fetchone()
    return int(row[0] or 0)


def measure_index_cost(docs: int, chars: int, seed: int = 7) -> dict:
    """What `doc_grams_by_doc` costs in pages, on the shipped table shape.

    ADR-0028 accepted the index because the delete's walk was the corpus, and said the index
    "costs space" without saying how much — the same defect P3.8 was raised about. The table here
    is the shipped one (`PRIMARY KEY (gram, doc_id)`, WITHOUT ROWID) built from the same pairs the
    layout probe measures, so the index is weighed against the table it actually lives beside.
    """
    per_doc = {d: grams_of(zipf_text(chars, seed=seed + d)) for d in range(docs)}
    # Sorted on purpose: `grams_of` returns a SET, so its iteration order follows the process's
    # hash seed, and insertion order reaches SQLite's page fill (measured 2026-12-13: the same
    # 5,636 rows came out 77,824 B under one seed and 81,920 B under another). The layout half
    # above still has that leak; this block does not, so its bytes are the stable figure.
    pairs = sorted((g, d) for d, grams in per_doc.items() for g in grams)

    with tempfile.TemporaryDirectory() as tmp:
        conn = sqlite3.connect(pathlib.Path(tmp) / "index_cost.db")
        conn.execute("CREATE TABLE doc_grams (gram TEXT NOT NULL, doc_id INTEGER NOT NULL,"
                     " PRIMARY KEY(gram, doc_id)) WITHOUT ROWID")
        conn.executemany("INSERT INTO doc_grams VALUES (?,?)", pairs)
        conn.commit()
        table_only = _table_bytes(conn, "doc_grams")

        conn.execute("CREATE INDEX doc_grams_by_doc ON doc_grams(doc_id)")
        conn.commit()
        table_with_index = _table_bytes(conn, "doc_grams")
        index_bytes = _table_bytes(conn, "doc_grams_by_doc")

        plan = conn.execute("EXPLAIN QUERY PLAN DELETE FROM doc_grams WHERE doc_id = ?",
                            (0,)).fetchall()
        rows = conn.execute("SELECT COUNT(*) FROM doc_grams").fetchone()[0]
        conn.close()

    return {
        "grams_rows": rows,
        "table_bytes": table_only,
        "table_bytes_with_index": table_with_index,
        "index_bytes": index_bytes,
        "index_percent_of_table": round(index_bytes / table_only * 100, 2) if table_only else 0,
        "index_bytes_per_row": round(index_bytes / rows, 2) if rows else 0,
        "delete_plan": " | ".join(str(r[-1]) for r in plan),
    }


def measure_shape(docs: int, chars: int, seed: int = 7) -> dict:
    from lexora.zstd_core import compress  # the payload these grams index

    per_doc = {d: grams_of(zipf_text(chars, seed=seed + d)) for d in range(docs)}
    canonical = "".join(zipf_text(chars, seed=seed + d) for d in range(docs)).encode("utf-8")
    stored_bytes = len(compress(canonical, level=9))

    # Sorted on purpose, for the same reason `measure_index_cost` sorts: `grams_of` returns a
    # SET, so iteration order follows the process's hash seed and reaches SQLite's page fill.
    # Measured 2026-12-14 on the 50-document shape: the same 22,464 pairs came out 1,495,040 B
    # under seeds 0/2/3 and 1,499,136 B under seed 1, i.e. 6.68x and 6.70x the payload from one
    # process to the next. A ratio quoted to two decimals cannot come from a measurement that
    # moves with PYTHONHASHSEED.
    pairs = sorted((g, d) for d, grams in per_doc.items() for g in grams)

    with tempfile.TemporaryDirectory() as tmp:
        conn = sqlite3.connect(pathlib.Path(tmp) / "variants.db")
        conn.execute("CREATE TABLE a_current (gram TEXT NOT NULL, doc_id INTEGER NOT NULL,"
                     " PRIMARY KEY(gram, doc_id)) WITHOUT ROWID")
        conn.execute("CREATE TABLE b_hash32 (h INTEGER NOT NULL, doc_id INTEGER NOT NULL,"
                     " PRIMARY KEY(h, doc_id)) WITHOUT ROWID")
        conn.execute("CREATE TABLE c_hash4 (h BLOB NOT NULL, doc_id INTEGER NOT NULL,"
                     " PRIMARY KEY(h, doc_id)) WITHOUT ROWID")
        conn.execute("CREATE TABLE d_posting32 (h INTEGER PRIMARY KEY, docs BLOB NOT NULL)"
                     " WITHOUT ROWID")
        conn.execute("CREATE TABLE e_posting_text (gram TEXT PRIMARY KEY, docs BLOB NOT NULL)"
                     " WITHOUT ROWID")

        conn.executemany("INSERT INTO a_current VALUES (?,?)", pairs)
        conn.executemany("INSERT INTO b_hash32 VALUES (?,?)",
                         [(zlib.crc32(g.encode()), d) for g, d in pairs])
        conn.executemany("INSERT INTO c_hash4 VALUES (?,?)",
                         [(zlib.crc32(g.encode()).to_bytes(4, "little"), d) for g, d in pairs])

        postings: dict[int, set[int]] = {}
        postings_text: dict[str, set[int]] = {}
        for gram, doc in pairs:
            postings.setdefault(zlib.crc32(gram.encode()), set()).add(doc)
            postings_text.setdefault(gram, set()).add(doc)
        conn.executemany("INSERT INTO d_posting32 VALUES (?,?)",
                         [(h, _pack(v)) for h, v in postings.items()])
        conn.executemany("INSERT INTO e_posting_text VALUES (?,?)",
                         [(g, _pack(v)) for g, v in postings_text.items()])
        conn.commit()

        sizes = {}
        for name in VARIANTS:
            rows = conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
            size = _table_bytes(conn, name)
            sizes[name] = {"rows": rows, "bytes": size,
                           "bytes_per_row": round(size / rows, 2) if rows else 0}
        conn.close()

    distinct_grams = len({g for g, _ in pairs})
    distinct_hashes = len({zlib.crc32(g.encode()) for g, _ in pairs})
    base = sizes["a_current"]["bytes"] or 1
    for name, data in sizes.items():
        data["vs_current"] = round(base / data["bytes"], 2) if data["bytes"] else None

    return {
        "documents": docs,
        "chars_per_document": chars,
        "canonical_bytes": len(canonical),
        "stored_payload_bytes_zstd9": stored_bytes,
        "gram_doc_pairs": len(pairs),
        "distinct_grams": distinct_grams,
        "distinct_crc32": distinct_hashes,
        "hash_collisions": distinct_grams - distinct_hashes,
        "layouts": sizes,
        "current_vs_stored_payload": round(sizes["a_current"]["bytes"] / stored_bytes, 2),
        "best_packing_vs_stored_payload": round(
            min(v["bytes"] for v in sizes.values()) / stored_bytes, 2
        ),
    }


# --- the read path: what a short query costs, measured the way the delete was ---------------

#: The corpus sizes the lookup is measured at. Three, because the claim under test is
#: "constant as the corpus grows" and two points can only show a difference, not a plateau.
LOOKUP_WALK_SIZES = (2, 16, 64)

#: A gram exactly one document holds, so the posting list stays one row while the corpus grows.
#: Without it the measurement would be measuring the answer set, not the plan.
LOOKUP_TARGET_BODY = ("hello world target document body text here ") * 5 + " xqxq "
LOOKUP_FILLER_BODY = "filler {i} alpha beta gamma delta epsilon zeta eta theta "
LOOKUP_GRAM = "xq"

#: The statement that shipped before 2026-12-17: the same join as `GRAMS_LOOKUP_SQL`, written
#: with `JOIN` so SQLite is free to drive from `documents_live`. Kept here as the "before" arm —
#: a measurement with no before cannot show that a change did anything.
LOOKUP_BEFORE_SQL = (
    "SELECT g.doc_id FROM doc_grams g JOIN documents d ON d.doc_id = g.doc_id"
    " WHERE g.gram = ? AND d.deleted = 0 AND d.superseded = 0"
)


def measure_lookup_walk(root: pathlib.Path | None = None) -> dict:
    """Is a short query bounded by the gram, or by the corpus?

    ADR-0028 fixed the *write* side: `DELETE ... WHERE doc_id = ?` walked the corpus until it had
    an index. The read side was never measured, and the worklist row that raised it assumed the
    cause was the bare statement scanning a `WITHOUT ROWID` table. Measured, that assumption is
    wrong twice over: `SELECT doc_id FROM doc_grams WHERE gram = ?` plans as
    `SEARCH doc_grams USING PRIMARY KEY (gram=?)` — a key lookup, never a scan — and the statement
    that actually ships was the one walking the corpus, because with a plain `JOIN` SQLite drove
    from `documents_live` and probed `doc_grams_by_doc` once per live document.

    So both arms are measured, on the real `Catalog` at three corpus sizes, with a gram exactly one
    document holds:

    * `plan` / `vm_steps` for `LOOKUP_BEFORE_SQL` — the statement as it shipped;
    * `plan` / `vm_steps` for `GRAMS_LOOKUP_SQL` — the shipped one, with the loop order pinned.

    `vm_steps` is SQLite's own work, counted by a progress handler with a granularity of 1, so the
    figure is the statement's instruction count and not a stopwatch reading. Nothing is written.
    """
    from lexora.catalog import GRAMS_LOOKUP_SQL, Catalog

    sizes: dict[str, dict] = {}
    for fillers in LOOKUP_WALK_SIZES:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(root or tmp) / f"lookup-{fillers}"
            catalog = Catalog(base / "db", create=True)
            try:
                catalog.add("target.txt", LOOKUP_TARGET_BODY.encode(), title="Target",
                            tokenizer="trigram")
                for i in range(fillers):
                    catalog.add(f"filler-{i}.txt",
                                (LOOKUP_FILLER_BODY.format(i=i) * 3).encode(),
                                title=f"Filler {i}", tokenizer="trigram")
                conn = catalog._conn
                sizes[str(fillers)] = {
                    "live_documents": conn.execute(
                        "SELECT COUNT(*) FROM documents WHERE deleted = 0 AND superseded = 0"
                    ).fetchone()[0],
                    "grams_in_table": conn.execute("SELECT COUNT(*) FROM doc_grams").fetchone()[0],
                    "posting_rows": conn.execute(
                        "SELECT COUNT(*) FROM doc_grams WHERE gram = ?", (LOOKUP_GRAM,)
                    ).fetchone()[0],
                    "before": _measure_lookup(conn, LOOKUP_BEFORE_SQL),
                    "after": _measure_lookup(conn, GRAMS_LOOKUP_SQL),
                }
            finally:
                catalog.close()

    first, last = (sizes[str(n)] for n in (LOOKUP_WALK_SIZES[0], LOOKUP_WALK_SIZES[-1]))
    corpus_ratio = last["live_documents"] / max(first["live_documents"], 1)
    before_ratio = last["before"]["vm_steps"] / max(first["before"]["vm_steps"], 1)
    after_ratio = last["after"]["vm_steps"] / max(first["after"]["vm_steps"], 1)
    return {
        "sizes": sizes,
        "gram": LOOKUP_GRAM,
        "corpus_ratio": round(corpus_ratio, 2),
        "before_ratio": round(before_ratio, 2),
        "after_ratio": round(after_ratio, 2),
        "the_shipped_lookup_is_bounded_by_the_gram": corpus_ratio > 3 and after_ratio < 1.5,
        "the_old_join_was_bounded_by_the_corpus": before_ratio > 3,
        "note": (
            "vm_steps is SQLite's own work for the statement, counted by a progress handler at "
            "granularity 1; the posting list is one row at every size, so any growth is the "
            "plan, not the answer"
        ),
    }


def _measure_lookup(conn: sqlite3.Connection, statement: str) -> dict:
    """One statement, one database: what it plans, how much work it spends, what it returns."""
    plan = " | ".join(str(row[-1]) for row in
                      conn.execute("EXPLAIN QUERY PLAN " + statement, (LOOKUP_GRAM,)))
    ticks = [0]

    def count() -> int:
        ticks[0] += 1
        return 0

    conn.set_progress_handler(count, 1)
    try:
        rows = conn.execute(statement, (LOOKUP_GRAM,)).fetchall()
    finally:
        conn.set_progress_handler(None, 0)
    return {
        "plan": plan,
        "rows": len(rows),
        "vm_steps": ticks[0],
        "drives_from": "doc_grams" if plan.startswith("SEARCH g USING PRIMARY KEY") else "documents",
    }


def _measure_sql(conn: sqlite3.Connection, statement: str, params: tuple = ()) -> dict:
    """One statement, one database: what it plans, how much work it spends, what it returns."""
    plan = " | ".join(str(row[-1]) for row in
                      conn.execute("EXPLAIN QUERY PLAN " + statement, params))
    ticks = [0]

    def count() -> int:
        ticks[0] += 1
        return 0

    conn.set_progress_handler(count, 1)
    try:
        rows = conn.execute(statement, params).fetchall()
    finally:
        conn.set_progress_handler(None, 0)
    return {
        "plan": plan,
        "rows": len(rows),
        "vm_steps": ticks[0],
        "drives_from": "doc_grams" if plan.startswith("SEARCH g USING PRIMARY KEY") else "documents",
    }


def _measure_lookup(conn: sqlite3.Connection, statement: str) -> dict:
    return _measure_sql(conn, statement, (LOOKUP_GRAM,))


# --- the other half of a short query: the uncovered walk ------------------------------------

#: The same three corpus sizes the lookup is measured at, so the two halves of one short query
#: can be read against a single corpus ratio instead of two.
UNCOVERED_WALK_SIZES = LOOKUP_WALK_SIZES


def measure_uncovered_walk(root: pathlib.Path | None = None) -> dict:
    """Is the walk that finds uncovered documents bounded by anything, and what did the count cost?

    `_gram_uncovered()` asks which live trigram documents hold no gram — a set difference between
    `documents` and `doc_grams(doc_id)`. No index answers a difference, so the walk is the live
    documents either way; what was never measured is that it runs on EVERY short query, and that
    it used to run **twice**: `COUNT(*)` for a total, then a `LIMIT`ed read of the same rows. The
    total was only ever compared against the limit, so the second walk bought nothing.

    Three arms on the real `Catalog` at 3 / 17 / 65 live documents, every document trigram-tokenised:

    * `before` — `GRAMS_UNCOVERED_COUNT_SQL` then `GRAMS_UNCOVERED_ROWS_SQL`, as it shipped;
    * `after` — `GRAMS_UNCOVERED_ROWS_SQL` alone, one row beyond the limit (what ships now);
    * the same two with exactly ONE document's grams dropped, which is the state the walk exists
      to find — a catalog that was never backfilled, or a blob that failed verification.

    `vm_steps` is SQLite's own work, counted by a progress handler at granularity 1, the same
    instrument the lookup half uses. Nothing is written to the catalog being measured.
    """
    from lexora.catalog import (
        GRAMS_UNCOVERED_COUNT_SQL,
        GRAMS_UNCOVERED_ROWS_SQL,
        SHORT_QUERY_SCAN_LIMIT,
        Catalog,
    )

    rows_limit = SHORT_QUERY_SCAN_LIMIT + 1

    def arms(conn: sqlite3.Connection) -> dict:
        count_arm = _measure_sql(conn, GRAMS_UNCOVERED_COUNT_SQL)
        rows_arm = _measure_sql(conn, GRAMS_UNCOVERED_ROWS_SQL, (rows_limit,))
        shipped = _measure_sql(conn, GRAMS_UNCOVERED_ROWS_SQL, (rows_limit,))
        return {
            "before": {
                "plan": rows_arm["plan"],
                "count_plan": count_arm["plan"],
                "count_rows": count_arm["rows"],
                "rows": rows_arm["rows"],
                "vm_steps": count_arm["vm_steps"] + rows_arm["vm_steps"],
                "count_vm_steps": count_arm["vm_steps"],
                "rows_vm_steps": rows_arm["vm_steps"],
            },
            "after": shipped,
        }

    sizes: dict[str, dict] = {}
    for fillers in UNCOVERED_WALK_SIZES:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(root or tmp) / f"uncovered-{fillers}"
            catalog = Catalog(base / "db", create=True)
            try:
                catalog.add("target.txt", LOOKUP_TARGET_BODY.encode(), title="Target",
                            tokenizer="trigram")
                for i in range(fillers):
                    catalog.add(f"filler-{i}.txt",
                                (LOOKUP_FILLER_BODY.format(i=i) * 3).encode(),
                                title=f"Filler {i}", tokenizer="trigram")
                conn = catalog._conn
                live = conn.execute(
                    "SELECT COUNT(*) FROM documents WHERE deleted = 0 AND superseded = 0"
                ).fetchone()[0]
                covered = arms(conn)

                # Exactly one document loses its grams: the state the walk is looking for.
                victim = conn.execute(
                    "SELECT doc_id FROM documents WHERE path = 'filler-0.txt'"
                ).fetchone()[0]
                catalog._grams_delete(victim)
                one_uncovered = arms(conn)
                sizes[str(fillers)] = {
                    "live_documents": live,
                    "grams_in_table": conn.execute(
                        "SELECT COUNT(*) FROM doc_grams"
                    ).fetchone()[0],
                    "covered": covered,
                    "one_uncovered": one_uncovered,
                }
            finally:
                catalog.close()

    first, last = (sizes[str(n)] for n in (UNCOVERED_WALK_SIZES[0], UNCOVERED_WALK_SIZES[-1]))
    corpus_ratio = last["live_documents"] / max(first["live_documents"], 1)
    before_ratio = last["covered"]["before"]["vm_steps"] / max(
        first["covered"]["before"]["vm_steps"], 1
    )
    after_ratio = last["covered"]["after"]["vm_steps"] / max(
        first["covered"]["after"]["vm_steps"], 1
    )
    return {
        "sizes": sizes,
        "corpus_ratio": round(corpus_ratio, 2),
        "before_ratio": round(before_ratio, 2),
        "after_ratio": round(after_ratio, 2),
        "steps_per_live_document": round(
            last["covered"]["after"]["vm_steps"] / max(last["live_documents"], 1), 2
        ),
        "the_walk_is_bounded_by_the_corpus": after_ratio > 3,
        "the_count_walked_the_documents_a_second_time": before_ratio > 3,
        "note": (
            "vm_steps is SQLite's own work for the statement, counted by a progress handler at "
            "granularity 1. The before arm is the two statements that shipped (COUNT then a "
            "LIMITed read of the same rows), summed; the after arm is the single LIMIT+1 read "
            "that ships now. 'covered' is the normal catalog; 'one_uncovered' drops one "
            "document's grams, which is the state the walk exists to find"
        ),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=pathlib.Path, default=None)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args(argv)

    results = {
        "probe": "gram_index_probe",
        "question": "what would packing doc_grams buy, and what would it cost in exactness?",
        "note": (
            "Synthetic Zipfian Chinese, shapes chosen to separate row-count cost from "
            "gram-width cost. Not a measurement of the corpus. Both halves sort their pairs "
            "before insert, so the byte figures are reproducible: measured 2026-12-14 across "
            "PYTHONHASHSEED 0-3, every layout returns the same bytes. Before the layout half "
            "sorted (2026-12-13) the same 22,464 pairs on the 50-document shape measured "
            "1,495,040 B under seeds 0/2/3 and 1,499,136 B under seed 1."
        ),
        "shapes": {},
    }
    for label, docs, chars in SHAPES:
        result = measure_shape(docs, chars, seed=args.seed)
        result["index_cost"] = measure_index_cost(docs, chars, seed=args.seed)
        results["shapes"][label] = result
        print(f"\n=== {label}: {docs} docs x {chars} chars ===")
        print(f"  stored payload (zstd-9): {result['stored_payload_bytes_zstd9']:,} B · "
              f"{result['gram_doc_pairs']:,} pairs · {result['distinct_grams']:,} distinct grams")
        for name in VARIANTS:
            d = result["layouts"][name]
            print(f"  {name:15s} rows={d['rows']:8,}  bytes={d['bytes']:10,}  "
                  f"{d['bytes_per_row']:6.2f} B/row  {d['vs_current']}x")
        print(f"  current layout = {result['current_vs_stored_payload']}x the stored payload; "
              f"best packing = {result['best_packing_vs_stored_payload']}x; "
              f"32-bit collisions = {result['hash_collisions']}")
        ic = result["index_cost"]
        print(f"  doc_grams_by_doc: {ic['index_bytes']:,} B = "
              f"{ic['index_percent_of_table']}% of the {ic['table_bytes']:,} B table "
              f"({ic['index_bytes_per_row']} B/row) · plan: {ic['delete_plan']}")

    lookup = measure_lookup_walk()
    results["lookup"] = lookup
    print("\n=== the read path: one gram, one posting row, three corpora ===")
    for size in lookup["sizes"].values():
        before, after = size["before"], size["after"]
        print(f"  {size['live_documents']:3d} live docs · {size['grams_in_table']:6,} gram rows · "
              f"posting={size['posting_rows']} · "
              f"before: {before['vm_steps']:4d} steps ({before['drives_from']}) · "
              f"after: {after['vm_steps']:4d} steps ({after['drives_from']})")
    print(f"  corpus ×{lookup['corpus_ratio']} · old join ×{lookup['before_ratio']} · "
          f"shipped ×{lookup['after_ratio']}")

    uncovered = measure_uncovered_walk()
    results["uncovered"] = uncovered
    print("\n=== the other half of a short query: which documents the index does not hold ===")
    for size in uncovered["sizes"].values():
        cov = size["covered"]
        print(f"  {size['live_documents']:3d} live docs · {size['grams_in_table']:6,} gram rows · "
              f"covered: before {cov['before']['vm_steps']:5d} steps "
              f"(count {cov['before']['count_vm_steps']:d} + rows "
              f"{cov['before']['rows_vm_steps']:d}) · after {cov['after']['vm_steps']:5d} steps · "
              f"1 uncovered → {size['one_uncovered']['after']['rows']} row(s)")
    print(f"  corpus ×{uncovered['corpus_ratio']} · before ×{uncovered['before_ratio']} · "
          f"after ×{uncovered['after_ratio']} · "
          f"{uncovered['steps_per_live_document']} steps per live document")

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
        print(f"\nwritten: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""P3.10 — what does ADDING a document to the gram index cost, per gram or per chunk?

The claim this probe settles: schema v4 made a gram LOOKUP cost the size of the answer
(ADR-0024) and a gram DELETE cost the size of the document (ADR-0028), but the WRITE side
was still the naive one — `_grams_write` merged a document's id into every posting list it
holds one list at a time, a `SELECT` and an `INSERT` per gram, so an add cost roughly two
round trips per gram it touched. ADR-0028's artifact measured 1,044 grams for a
1,200-character document, which is ~2,000 statements per add.

Two variants, the same corpus and the same document:

============================  ==================================================
`per_gram`                    the loop this change replaces: read one list,
                              merge, write one list, per gram
`batched`                     the shipped form: read a CHUNK of lists with one
                              `WHERE gram IN (...)`, merge in memory, write the
                              chunk back with one `executemany` (ADR-0029)
============================  ==================================================

What it reports per variant: the `doc_grams` statements the add issued, how many of those
were reads, and wall time. **Statement counts are the primary figure** — they do not move
with the machine, the cache or the load — and wall time is reported for context only.

It also checks the thing that makes the comparison worth anything: the two catalogs, one
written each way, must hold BYTE-IDENTICAL posting lists. A write path that is fast and
stores something else is not a fix, so `postings_identical` is a field in the artifact and
a false one is a failed probe, not a footnote.

    python benchmarks/gram_write_probe.py --out benchmarks/results-gram-write.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import random
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from lexora.catalog import (  # noqa: E402
    _GRAM_WRITE_CHUNK,
    Catalog,
    _digest_pack,
    _pack_postings,
    _unpack_postings,
)

# The same committed Zipfian pool the other two gram probes use, so all three artifacts
# describe one vocabulary rather than three ad-hoc generators.
POOL = (
    "的一是了我不人在他有这个上们来到时大地为子中你说生国年着就那和要她出也得里后自以会家可下"
    "而过天去能对小多然于心学么之都好看起发当没成只如事把还用第样道想作种开美总从无情己面最"
    "女但现前些所同日手又又行意动方期它头经长儿回位分爱老因很给名法间斯知世什两次使身者被高已"
    "亲其进此话常与活正感"
)

#: (label, documents, characters per document) — the same shapes as the delete probe, so
#: the write and delete artifacts describe the same corpora.
SHAPES = (
    ("small", 50, 300),
    ("named", 500, 1200),
)


def _body(rng: random.Random, chars: int) -> str:
    """Zipfian-ish Chinese prose: common characters recur, so bigrams recur across docs."""
    weights = [1.0 / (i + 1) ** 0.9 for i in range(len(POOL))]
    return "".join(rng.choices(POOL, weights=weights, k=chars))


def _per_gram_write(store: Catalog, doc_id: int, grams: set[str]) -> None:
    """The pre-ADR-0029 loop, reproduced against the same connection.

    Kept in the probe rather than in `catalog.py`: it is the thing being measured, and a
    slower path left in the shipped module would be a path something eventually calls.
    """
    for gram in grams:
        row = store._conn.execute(
            "SELECT postings FROM doc_grams WHERE gram = ?", (gram,)
        ).fetchone()
        ids = _unpack_postings(row["postings"]) if row else []
        if doc_id in ids:
            continue
        ids.append(doc_id)
        store._conn.execute(
            "INSERT INTO doc_grams(gram, postings) VALUES (?, ?)"
            " ON CONFLICT(gram) DO UPDATE SET postings = excluded.postings",
            (gram, _pack_postings(ids)),
        )
    # The digest and the coverage marker are the same two statements the shipped path
    # writes, so the two catalogs differ only in how the posting lists were written.
    if grams:
        store._conn.execute(
            "INSERT OR REPLACE INTO doc_gram_digest(doc_id, grams) VALUES (?, ?)",
            (doc_id, _digest_pack(grams)),
        )
        store._conn.execute(
            "INSERT OR IGNORE INTO doc_gram_docs(doc_id) VALUES (?)", (doc_id,)
        )


def _counted_add(store: Catalog, path: str, body: str, writer) -> dict:
    """Add one document, counting the statements that touch `doc_grams`.

    The trace callback is the measurement: a statement count is not a timing, so it does
    not move with the machine, the cache or the load.
    """
    stats = {"doc_grams_statements": 0, "posting_lists_read": 0}

    def trace(sql: str) -> None:
        lowered = sql.lower()
        if "doc_grams" not in lowered:
            return
        stats["doc_grams_statements"] += 1
        if lowered.lstrip().startswith("select") and "postings" in lowered:
            stats["posting_lists_read"] += 1

    store._conn.set_trace_callback(trace)
    try:
        start = time.perf_counter()
        writer(store, path, body)
        elapsed = time.perf_counter() - start
    finally:
        store._conn.set_trace_callback(None)
    stats["seconds"] = round(elapsed, 4)
    return stats


def _shipped_add(store: Catalog, path: str, body: str) -> None:
    """The add as the module ships it."""
    store.add(path, body.encode("utf-8"), tokenizer="trigram")


def _per_gram_add(store: Catalog, path: str, body: str) -> None:
    """The add with only the gram write replaced by the per-gram loop.

    The instance attribute shadows the bound method, so the rest of `add()` — the blob,
    the row, the FTS row — runs exactly as it ships and only the gram write differs.
    """
    store._grams_write = lambda doc_id, grams: _per_gram_write(store, doc_id, grams)
    store.add(path, body.encode("utf-8"), tokenizer="trigram")


def _index_digest(store: Catalog) -> str:
    """One hash over every posting list, in gram order: the index's content, not its bytes."""
    sha = hashlib.sha256()
    for row in store._conn.execute("SELECT gram, postings FROM doc_grams ORDER BY gram"):
        sha.update(row["gram"].encode("utf-8"))
        sha.update(b"\x00")
        sha.update(row["postings"])
    return sha.hexdigest()


def _measure(store_root: pathlib.Path, bodies: dict[str, str], extra: tuple[str, str],
             writer, seed: int) -> tuple[dict, str]:
    """Build one catalog with `bodies`, then time adding `extra` on top of it."""
    with Catalog(store_root, create=True) as store:
        for path, body in bodies.items():
            store.add(path, body.encode("utf-8"), tokenizer="trigram")
        vocabulary = store._conn.execute("SELECT COUNT(*) FROM doc_grams").fetchone()[0]
        added = _counted_add(store, extra[0], extra[1], writer)
        added["grams_in_document"] = len(store._grams(extra[1]))
        added["documents"] = len(bodies) + 1
        added["distinct_grams"] = store._conn.execute(
            "SELECT COUNT(*) FROM doc_grams"
        ).fetchone()[0]
        return added, _index_digest(store), vocabulary


def measure_shape(docs: int, chars: int, *, seed: int = 7) -> dict:
    rng = random.Random(seed)
    bodies = {f"doc{i:04d}.txt": _body(rng, chars) for i in range(docs)}
    # The same document is added on top of each catalog, so the comparison is between
    # write paths and not between corpora.
    extra = ("newdoc.txt", _body(random.Random(seed + 1), chars))

    root = pathlib.Path(tempfile.mkdtemp(prefix="lexora-gram-write-"))
    per_gram, per_gram_index, vocabulary = _measure(
        root / "per-gram", bodies, extra, _per_gram_add, seed)
    batched, batched_index, _ = _measure(
        root / "batched", bodies, extra, _shipped_add, seed)

    grams = batched["grams_in_document"]
    chunks = max(1, -(-grams // _GRAM_WRITE_CHUNK))
    return {
        "documents": docs,
        "characters_per_document": chars,
        "distinct_grams_before": vocabulary,
        "grams_in_document": grams,
        "chunk_size": _GRAM_WRITE_CHUNK,
        "chunks": chunks,
        "adds": {"per_gram": per_gram, "batched": batched},
        "statements_ratio": (
            round(per_gram["doc_grams_statements"] / batched["doc_grams_statements"], 1)
            if batched["doc_grams_statements"] else 0
        ),
        "postings_identical": per_gram_index == batched_index,
        "index_sha256": batched_index,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=pathlib.Path, default=None)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args(argv)

    import sqlite3

    shapes = {label: measure_shape(docs, chars, seed=args.seed)
              for label, docs, chars in SHAPES}
    artifact = {
        "probe": "gram_write_probe",
        "question": "what does adding one document to the gram index cost, and does "
                    "batching the write change what is stored?",
        "note": "Synthetic Zipfian Chinese from the committed pool, trigram tokenizer. "
                "Statement counts are the primary figures; seconds are reported for "
                "context. postings_identical must be true.",
        "sqlite": sqlite3.sqlite_version,
        "shapes": shapes,
    }
    text = json.dumps(artifact, indent=1, ensure_ascii=False) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        print(text)
    return 0 if all(s["postings_identical"] for s in shapes.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""P3.10 — an add is bounded by chunks of grams, not by grams.

Schema v4 gave the gram index a fast lookup (ADR-0024) and ADR-0028 gave it a delete
bounded by the document. The write side was still the naive one: `_grams_write` merged a
document's id into every posting list it holds **one list at a time** — a `SELECT` and an
`INSERT` per gram. `benchmarks/gram_write_probe.py` measured it (500 documents, a
1,018-gram document: 1,036 posting-list reads, 2,072 `doc_grams` statements, 0.34 s) and
then measured the fix: read a CHUNK of lists with one `WHERE gram IN (...)`, merge in
memory, write the chunk back with one `executemany` — 3 reads, 1,039 statements.

The tests here hold the implementation to the three things that measurement assumed:

* the result is BYTE-IDENTICAL to the per-gram loop — a faster write path that stores
  something else is not a fix, so the reference loop is reproduced here and both indexes
  are compared;
* the reads are CHUNKS — a count, not a timing, so it cannot flake on a loaded machine;
* nothing is lost at a chunk boundary or on a re-add — a document spanning several chunks
  is fully indexed, and adding the same document twice leaves each list holding one id.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from lexora.catalog import (
    _GRAM_WRITE_CHUNK,
    Catalog,
    _digest_unpack,
    _pack_postings,
    _unpack_postings,
)

HAN = "今天天气很好我们一起去公园散步湖边的柳树在风里轻轻摇"
MORE = "孩子们在草地上奔跑老人坐在长椅上读书猫在屋檐下打盹"
OTHER = "naïve café — ǅungla, İstanbul, an ﬃ ligature and a 😀"
LONG = HAN + MORE + OTHER + HAN + "的老人和孩子" + MORE + HAN + OTHER


@pytest.fixture()
def store(tmp_path: Path) -> Catalog:
    with Catalog(tmp_path / "catalog", create=True) as cat:
        yield cat


def _per_gram_write(store: Catalog, doc_id: int, grams: set[str]) -> None:
    """The loop this change replaces, as the reference implementation.

    Reproduced here rather than left in `catalog.py`: it is what the shipped path is
    checked against, and a slower path in the shipped module is a path something calls.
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


def _index_sha(store: Catalog) -> str:
    sha = hashlib.sha256()
    for row in store._conn.execute("SELECT gram, postings FROM doc_grams ORDER BY gram"):
        sha.update(row["gram"].encode("utf-8"))
        sha.update(b"\x00")
        sha.update(row["postings"])
    return sha.hexdigest()


def _counted_add(store: Catalog, path: str, body: str) -> dict:
    """Add one document, counting the `doc_grams` statements and list reads.

    Statement counts do not move with the machine, the cache or the load, which is why
    they are the figure the probe and these tests use.
    """
    stats = {"statements": 0, "lists_read": 0}

    def trace(sql: str) -> None:
        lowered = sql.lower()
        if "doc_grams" not in lowered:
            return
        stats["statements"] += 1
        if lowered.lstrip().startswith("select") and "postings" in lowered:
            stats["lists_read"] += 1

    store._conn.set_trace_callback(trace)
    try:
        store.add(path, body.encode("utf-8"), tokenizer="trigram")
    finally:
        store._conn.set_trace_callback(None)
    return stats


def _long_body() -> str:
    """A body long enough to span several chunks, whatever the chunk size is.

    Distinct characters, not repeated prose: repeating a paragraph saturates its bigrams
    after the second copy, so the gram count would stop growing and the fixture would
    never cross the boundary. `n` distinct characters give `2n - 1` grams.
    """
    return "".join(chr(0x4E00 + i) for i in range(_GRAM_WRITE_CHUNK + 50))


def test_the_batched_write_stores_the_same_index_as_the_per_gram_loop(
    tmp_path: Path,
) -> None:
    bodies = {"a.txt": HAN, "b.txt": MORE, "c.txt": OTHER, "d.txt": LONG}
    digests = {}
    for variant in ("per_gram", "batched"):
        with Catalog(tmp_path / variant, create=True) as store:
            if variant == "per_gram":
                store._grams_write = (
                    lambda doc_id, grams, s=store: _per_gram_write(s, doc_id, grams)
                )
            for path, body in bodies.items():
                store.add(path, body.encode("utf-8"), tokenizer="trigram")
            digests[variant] = _index_sha(store)
    assert digests["per_gram"] == digests["batched"]


def test_an_add_reads_one_statement_per_chunk_not_one_per_gram(store: Catalog) -> None:
    store.add("seed.txt", HAN.encode("utf-8"), tokenizer="trigram")
    body = _long_body()
    # The path is indexed too — `_grams_insert` takes the path, the title and the body —
    # so the count that matters is the document's whole gram set, not the body's.
    grams = len(store._grams(body) | store._grams("big.txt"))
    chunks = -(-grams // _GRAM_WRITE_CHUNK)

    stats = _counted_add(store, "big.txt", body)

    assert stats["lists_read"] == chunks, (
        f"{grams} grams should cost {chunks} reads, not {stats['lists_read']}"
    )
    # One insert per gram plus the digest and the coverage marker: the writes cannot be
    # fewer without changing the format, but the READS are what the vocabulary scales.
    assert stats["statements"] <= grams + chunks + 2


def test_a_document_spanning_several_chunks_is_indexed_completely(store: Catalog) -> None:
    body = _long_body()
    grams = store._grams(body) | store._grams("big.txt")
    assert len(grams) > _GRAM_WRITE_CHUNK, "the fixture must cross a chunk boundary"

    store.add("big.txt", body.encode("utf-8"), tokenizer="trigram")

    doc_id = store._conn.execute(
        "SELECT doc_id FROM documents WHERE path = 'big.txt' AND deleted = 0"
    ).fetchone()["doc_id"]
    digest = store._conn.execute(
        "SELECT grams FROM doc_gram_digest WHERE doc_id = ?", (doc_id,)
    ).fetchone()
    assert set(_digest_unpack(digest["grams"])) == grams

    missing = [
        gram for gram in grams
        if store._conn.execute(
            "SELECT postings FROM doc_grams WHERE gram = ?", (gram,)
        ).fetchone() is None
    ]
    assert missing == []


def test_writing_the_same_document_twice_leaves_one_id_per_list(store: Catalog) -> None:
    """The idempotency is per DOCUMENT ID, which is what `_grams_write` is given.

    Re-adding the same PATH is a new version and deliberately a new row (the supersede
    model), so it must gain a second id — that is the append-only behaviour, tested in
    `test_gram_postings.py`. Here the question is narrower: given one id, a repeated
    write must not append it twice.
    """
    body = HAN + MORE
    store.add("doc.txt", body.encode("utf-8"), tokenizer="trigram")
    doc_id = store._conn.execute(
        "SELECT doc_id FROM documents WHERE path = 'doc.txt' AND deleted = 0"
    ).fetchone()["doc_id"]
    grams = store._grams(body) | store._grams("doc.txt")

    first = {
        row["gram"]: _unpack_postings(row["postings"])
        for row in store._conn.execute("SELECT gram, postings FROM doc_grams")
    }
    store._grams_write(doc_id, grams)
    second = {
        row["gram"]: _unpack_postings(row["postings"])
        for row in store._conn.execute("SELECT gram, postings FROM doc_grams")
    }
    assert second == first
    assert all(len(ids) == 1 for ids in second.values())


def test_a_posting_list_stays_sorted_and_gains_one_id(tmp_path: Path) -> None:
    with Catalog(tmp_path / "catalog", create=True) as store:
        store.add("one.txt", HAN.encode("utf-8"), tokenizer="trigram")
        store.add("two.txt", HAN.encode("utf-8"), tokenizer="trigram")
        ids = _unpack_postings(store._conn.execute(
            "SELECT postings FROM doc_grams WHERE gram = ?", (HAN[0].casefold(),)
        ).fetchone()["postings"])
        assert ids == sorted(ids)
        assert len(ids) == 2


def test_a_prose_document_is_still_never_given_grams(store: Catalog) -> None:
    store.add("prose.txt", HAN.encode("utf-8"))
    assert store._conn.execute("SELECT COUNT(*) FROM doc_grams").fetchone()[0] == 0
    assert store._conn.execute(
        "SELECT COUNT(*) FROM doc_gram_digest"
    ).fetchone()[0] == 0


def test_the_short_query_path_still_finds_the_document_after_a_batched_write(
    store: Catalog,
) -> None:
    store.add("doc.txt", (HAN + MORE).encode("utf-8"), tokenizer="trigram")
    hits = store.search(HAN[:2])
    assert [hit.path for hit in hits] == ["doc.txt"]

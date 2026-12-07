"""`compact()` costs the corpus, not the change — and that is measured, not asserted.

ADR-0028 measured a delete by the posting lists it decoded and ADR-0029 measured a write by
the statements it issued. `compact()` had no such number, so this file holds the measurement
to its own claims:

* a **dry run** removes nothing and rebuilds nothing, so it must decode **zero** blobs —
  the control that proves the counter follows the rebuild rather than the dead rows;
* a real compaction decodes **exactly one blob per live document** and **exactly the live
  canonical bytes**, which is what "the rebuild re-reads the corpus" means as a number;
* it issues **zero** statements against `doc_grams` — the code comment says the gram index is
  deliberately not rebuilt here, and a comment is not evidence;
* removing **nothing** costs the same as removing two rows, because the cost is the corpus.

The artifact `benchmarks/results-compact.json` is checked against the same facts, so a
later change that quietly stops re-reading the corpus cannot leave a stale number behind.
"""

from __future__ import annotations

import json
import pathlib
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
BENCH = REPO / "benchmarks"
ARTIFACT = BENCH / "results-compact.json"

sys.path.insert(0, str(BENCH))

import compact_probe  # noqa: E402  (path insertion must come first)

from lexora.catalog import Catalog  # noqa: E402

#: Small on purpose: the claim is a COUNT, so it holds at any size and the suite stays fast.
DOCS = 12
CHARS = 200


def _catalog(tmp_path: pathlib.Path, *, docs: int = DOCS) -> Catalog:
    store = Catalog(tmp_path / "catalog", create=True)
    for i in range(docs):
        store.add(f"doc{i:03d}.txt", (f"body {i} " * CHARS).encode("utf-8"),
                  tokenizer="trigram")
    return store


def _live(store: Catalog) -> tuple[int, int]:
    row = store._conn.execute(
        "SELECT COUNT(*) AS n, COALESCE(SUM(b.canonical_bytes), 0) AS canonical"
        " FROM documents d JOIN blobs b ON b.sha256 = d.blob_sha256"
        " WHERE d.deleted = 0 AND d.superseded = 0"
    ).fetchone()
    return int(row["n"]), int(row["canonical"])


def test_a_dry_run_decodes_nothing(tmp_path) -> None:
    """The control. If this counts anything, the counter is not measuring the rebuild."""
    store = _catalog(tmp_path)
    try:
        store.add("doc000.txt", b"a new version of the same path", tokenizer="trigram")
        store.delete("doc001.txt")
        with compact_probe._Counted(store) as counted:
            report = store.compact(dry_run=True)
        stats = counted.snapshot()
    finally:
        store.close()

    assert report["documents_removed"] == 2, "the fixture did not create two dead rows"
    assert stats["blobs_decoded"] == 0
    assert stats["bytes_decoded"] == 0


def test_a_compaction_decodes_one_blob_per_live_document(tmp_path) -> None:
    """The number that makes the claim: the rebuild re-reads every live blob, once."""
    store = _catalog(tmp_path)
    try:
        store.add("doc000.txt", b"a new version of the same path", tokenizer="trigram")
        store.delete("doc001.txt")
        live_docs, live_bytes = _live(store)
        with compact_probe._Counted(store) as counted:
            report = store.compact()
        stats = counted.snapshot()
    finally:
        store.close()

    assert report["documents_removed"] == 2
    assert live_docs == DOCS - 1, "one superseded version and one tombstone, not two of each"
    assert stats["blobs_decoded"] == live_docs
    assert stats["bytes_decoded"] == live_bytes, (
        "the rebuild decoded something other than exactly the live canonical bytes, so it is "
        "not a straight re-read of the corpus"
    )


def test_a_compaction_issues_no_gram_statements(tmp_path) -> None:
    """The code comment says the gram index is not rebuilt. This is the artifact for it."""
    store = _catalog(tmp_path)
    try:
        store.add("doc000.txt", b"a new version of the same path", tokenizer="trigram")
        with compact_probe._Counted(store) as counted:
            store.compact()
        stats = counted.snapshot()
    finally:
        store.close()

    assert stats["doc_grams_statements"] == 0, (
        "compaction touched doc_grams; if that is now deliberate, the comment in "
        "_rebuild_index and benchmarks/results-compact.json are both wrong"
    )


def test_the_count_follows_the_rebuild_and_not_the_rows_removed(tmp_path, monkeypatch) -> None:
    """Stub the rebuild out and the count goes to zero: it measures the rebuild, not the rows."""
    store = _catalog(tmp_path)
    try:
        store.delete("doc001.txt")
        monkeypatch.setattr(Catalog, "_rebuild_index", lambda self: {"indexed": 0})
        with compact_probe._Counted(store) as counted:
            store.compact()
        stats = counted.snapshot()
    finally:
        store.close()

    assert stats["blobs_decoded"] == 0
    assert stats["bytes_decoded"] == 0


def test_removing_nothing_costs_the_same_as_removing_two_rows(tmp_path) -> None:
    """The finding, stated as a test: the cost is the corpus, not the change."""
    store = _catalog(tmp_path)
    try:
        live_docs, _ = _live(store)
        with compact_probe._Counted(store) as counted:
            report = store.compact()
        stats = counted.snapshot()
    finally:
        store.close()

    assert report["documents_removed"] == 0
    assert stats["blobs_decoded"] == live_docs, (
        "a compaction with nothing to remove still re-read the whole corpus — that is the "
        "cost the next change has to argue against, and it did not happen here"
    )


def test_the_probe_reports_the_fields_the_claim_needs() -> None:
    """The probe itself, small: the artifact's shape is what every other number rests on."""
    row = compact_probe.measure_shape(6, 120, seed=3)

    assert row["documents_added"] == 6
    assert row["live_documents"] == 5
    assert row["compact"]["documents_removed"] == 2
    assert row["compact"]["blobs_decoded"] == row["live_documents"]
    assert row["compact"]["doc_grams_statements"] == 0
    assert row["dry_run"]["blobs_decoded"] == 0
    assert row["corpus_re_read_ratio"] == 1.0
    assert row["blobs_decoded_per_live_document"] == 1.0


@pytest.mark.skipif(not ARTIFACT.exists(), reason="results-compact.json has not been generated")
def test_the_committed_artifact_still_describes_the_shipped_code() -> None:
    """A stale artifact is a wrong number in a document, which this project does not allow."""
    doc = json.loads(ARTIFACT.read_text(encoding="utf-8"))

    assert doc["probe"] == "compact"
    assert {row["shape"] for row in doc["shapes"]} == {"small", "named"}
    for row in doc["shapes"]:
        assert row["compact"]["documents_removed"] == doc["dead_rows_per_shape"]
        assert row["compact"]["blobs_decoded"] == row["live_documents"], (
            f"{row['shape']}: the artifact says {row['compact']['blobs_decoded']} blobs were "
            f"decoded for {row['live_documents']} live documents, so it was produced by a "
            "different code path than the one that ships"
        )
        assert row["compact"]["doc_grams_statements"] == 0
        assert row["dry_run"]["blobs_decoded"] == 0
        assert row["corpus_re_read_ratio"] == 1.0

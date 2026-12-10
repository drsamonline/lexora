"""`compact()` rebuilds its index when it must — and the report says which it did.

`benchmarks/results-compact-rebuild.json` measured that the rebuild is a REPAIR, not a
requirement: `_unindex` already removes a document's FTS rows on the happy path, so a
compaction of a healthy store has nothing to repair, and rebuilding anyway decodes every
live blob to prove it. So the rebuild is now conditional, and these tests are what keep
each half of that true:

* a healthy compaction does **not** decode the corpus and says so in its report;
* the failure path (a blob already gone when `_unindex` runs) **does** rebuild, because a
  stale posting is the one thing only a rebuild removes;
* `verify=True` rebuilds even when nothing is stale — that is the store-integrity check,
  and it is the only call that catches a corrupt live blob;
* a dry run measures nothing and rebuilds nothing, so `None` can never be read as `0`.
"""

from __future__ import annotations

import pathlib

import pytest

from lexora import catalog as cat_mod
from lexora.catalog import Catalog, CatalogError

PROSE = (
    b"It was the best of times, it was the worst of times, it was the age of wisdom, "
    b"it was the age of foolishness, it was the epoch of belief, it was the epoch of "
    b"incredulity, it was the season of Light, it was the season of Darkness.\n"
)


@pytest.fixture()
def store(tmp_path: pathlib.Path):
    c = Catalog(tmp_path / "db", create=True)
    yield c
    c.close()


def _blob_path(catalog: Catalog, sha: str) -> pathlib.Path:
    return catalog.root / f"{cat_mod.BLOB_DIR}/{sha[:2]}/{sha}.lxz"


def _all_fts_rowids(catalog: Catalog) -> list[int]:
    found: list[int] = []
    for table in cat_mod.FTS_TABLES:
        try:
            found.extend(r[0] for r in catalog._conn.execute(f"SELECT rowid FROM {table}"))
        except Exception:  # a table that does not exist yet has no rows
            continue
    return found


def test_a_healthy_compaction_does_not_decode_the_corpus(store: Catalog, monkeypatch) -> None:
    """The measured cost of the rebuild is the whole live corpus; a healthy compaction pays none of it."""
    store.add("keep.txt", PROSE)
    store.add("drop.txt", b"dead content about martens and their habits\n")
    store.delete("drop.txt")

    reads: list[str] = []
    real = Catalog._read_verified_blob

    def counting(self, sha, rel):  # noqa: ANN001 - mirrors the private signature
        reads.append(sha)
        return real(self, sha, rel)

    monkeypatch.setattr(Catalog, "_read_verified_blob", counting)
    report = store.compact()

    assert report["documents_removed"] == 1
    assert report["stale_postings"] == 0, "the happy path leaves nothing for the rebuild to repair"
    assert report["index_rebuilt"] is False
    assert report["blobs_verified"] is False
    assert reads == [], "a compaction with nothing to repair decoded a blob"
    # and the index it did not rebuild still answers
    assert [h.path for h in store.search("best")] == ["keep.txt"]
    assert [h.path for h in store.search("martens")] == []


def test_a_stale_posting_is_repaired_by_a_rebuild(store: Catalog) -> None:
    """The failure path: no blob when `_unindex` runs, so the FTS row survives — only a rebuild removes it."""
    store.add("keep.txt", PROSE)
    hit = store.add("lost.txt", b"a document about zebras and their stripes\n")
    _blob_path(store, hit.blob_sha256).unlink()   # the blob is gone before the delete
    assert store.delete("lost.txt") == 1         # `_unindex` cannot read it, so the row stays

    assert store._stale_posting_count() == 1, "the fixture did not leave a stale posting"

    report = store.compact()
    assert report["stale_postings"] == 1, "the rebuild ran without saying what it repaired"
    assert report["index_rebuilt"] is True
    assert report["blobs_verified"] is True
    assert _all_fts_rowids(store) == [store.get("keep.txt").doc_id]
    assert [h.path for h in store.search("zebras")] == []


def test_verify_forces_the_rebuild_on_a_clean_store(store: Catalog) -> None:
    """`verify=True` is the store-integrity check: it rebuilds even with nothing stale."""
    store.add("keep.txt", PROSE)

    plain = store.compact()
    assert plain["index_rebuilt"] is False and plain["blobs_verified"] is False

    checked = store.compact(verify=True)
    assert checked["documents_removed"] == 0
    assert checked["stale_postings"] == 0
    assert checked["index_rebuilt"] is True
    assert checked["blobs_verified"] is True
    assert [h.path for h in store.search("best")] == ["keep.txt"]


def test_a_corrupt_live_blob_is_caught_only_when_verification_is_asked_for(store: Catalog) -> None:
    """Skipping the rebuild skips the re-verification too — so `verify=True` is not optional when it matters."""
    store.add("keep.txt", PROSE)
    other = store.add("other.txt", b"another live document about otters\n")
    path = _blob_path(store, other.blob_sha256)
    path.write_bytes(b"not an lxz archive")

    assert store.compact()["blobs_verified"] is False, "the quiet compaction claimed a verification"
    with pytest.raises(CatalogError):
        store.compact(verify=True)


def test_a_dry_run_measures_nothing_and_rebuilds_nothing(store: Catalog) -> None:
    """`None` is not `0`: a dry run removed nothing, so there is no post-removal index to measure."""
    store.add("drop.txt", b"dead content about martens\n")
    store.delete("drop.txt")

    report = store.compact(dry_run=True)
    assert report["documents_removed"] == 1
    assert report["stale_postings"] is None
    assert report["index_rebuilt"] is False and report["blobs_verified"] is False
    assert store.stats()["documents"] == 1

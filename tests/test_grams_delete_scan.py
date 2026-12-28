"""`_grams_delete` — is the walk bounded by the document, or by the whole table?

`doc_grams` is keyed gram-first: `PRIMARY KEY (gram, doc_id)`, `WITHOUT ROWID`. That is the
right key for every query — they all ask "which documents hold this gram" — and the wrong
key for the one write that filters on the second column. `DELETE FROM doc_grams WHERE
doc_id = ?` cannot use a primary key whose leading column is `gram`, so before ADR-0028 it
planned as `SCAN doc_grams` and its cost was the size of the CORPUS, not of the document
being deleted.

PR #73 named the call (`_grams_delete_scan`) and nobody had measured it. Measured here on
the shape that shipped: 7 SQLite VM steps on a 192-row table against 35 on a 1,127-row
table, for the same 60-gram document — a 5× corpus paid 5× the work. With the index
`doc_grams_by_doc` the same statement plans as `SEARCH doc_grams USING COVERING INDEX
doc_grams_by_doc (doc_id=?)` and spends 4 steps at both sizes. `benchmarks/results-compact-rebuild.json`
carries the figures under `grams_walk`.

What keeps the claim honest is that each assertion below can go red, and was made to:

* drop the index and `test_the_shipped_delete_is_a_search_not_a_scan` and the two
  proportionality tests fail (`SCAN doc_grams`, walk ratio 5.0);
* index only on create and `test_an_existing_catalog_gains_the_index_when_it_is_opened`
  fails — every archive made before ADR-0028 would keep the corpus-wide walk;
* widen the shipped statement to `... WHERE doc_id = ? OR 1` and
  `test_a_delete_removes_that_documents_grams_and_no_others` fails, because the fillers
  lose their rows too;
* make `_grams_delete` a no-op and the same test fails on the target's own rows;
* report `grams_in_table` where `target_grams` belongs and the corpus ratio collapses to
  1.0, so `test_the_walk_stays_proportional_to_the_document` fails on its own claim.
"""

from __future__ import annotations

import json
import pathlib
import sqlite3
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "benchmarks"))

import compact_rebuild_probe as probe  # noqa: E402  (path insertion must come first)

from lexora.catalog import GRAMS_DELETE_SQL, Catalog  # noqa: E402

ARTIFACT = REPO / "benchmarks" / "results-compact-rebuild.json"
INDEX = "doc_grams_by_doc"


def _catalog_with(tmp_path: pathlib.Path, fillers: int) -> tuple[Catalog, int]:
    """One trigram target document beside `fillers` other trigram documents."""
    catalog = Catalog(tmp_path / "db", create=True)
    catalog.add("target.txt", probe.GRAM_TARGET_BODY.encode(), title="Target",
                tokenizer="trigram")
    target = catalog._conn.execute(
        "SELECT doc_id FROM documents WHERE path = 'target.txt'"
    ).fetchone()[0]
    for i in range(fillers):
        catalog.add(f"filler-{i}.txt",
                    (probe.GRAM_FILLER_BODY.format(i=i) * 3).encode(),
                    title=f"Filler {i}", tokenizer="trigram")
    return catalog, target


def _plan(catalog: Catalog, doc_id: int = 1) -> str:
    return " | ".join(
        str(tuple(row))
        for row in catalog._conn.execute(
            "EXPLAIN QUERY PLAN " + GRAMS_DELETE_SQL, (doc_id,)
        )
    )


def _grams(catalog: Catalog, doc_id: int | None = None) -> int:
    if doc_id is None:
        return catalog._conn.execute("SELECT COUNT(*) FROM doc_grams").fetchone()[0]
    return catalog._conn.execute(
        "SELECT COUNT(*) FROM doc_grams WHERE doc_id = ?", (doc_id,)
    ).fetchone()[0]


# -- the plan, which is the mechanism -----------------------------------------


def test_the_shipped_delete_is_a_search_not_a_scan(tmp_path: pathlib.Path) -> None:
    """The statement the code ships must use the index, not the primary key's blind spot."""
    catalog, target = _catalog_with(tmp_path, 2)
    try:
        plan = _plan(catalog, target)
    finally:
        catalog.close()
    assert "SCAN doc_grams" not in plan, (
        f"the delete plans a full table scan: {plan}"
    )
    assert f"USING COVERING INDEX {INDEX}" in plan, (
        f"the delete does not use {INDEX}: {plan}"
    )


def test_the_index_exists_on_a_fresh_catalog(tmp_path: pathlib.Path) -> None:
    catalog, _ = _catalog_with(tmp_path, 1)
    try:
        names = {
            row["name"]
            for row in catalog._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }
    finally:
        catalog.close()
    assert INDEX in names


def test_an_existing_catalog_gains_the_index_when_it_is_opened(
    tmp_path: pathlib.Path,
) -> None:
    """A v3 archive made before ADR-0028 must not keep the corpus-wide walk.

    `CREATE TABLE IF NOT EXISTS` does nothing to a table that already exists, so the index
    has to be created on open rather than only at create — otherwise every archive in the
    world keeps the scan and the fix only ever reaches new ones.
    """
    catalog, _ = _catalog_with(tmp_path, 1)
    catalog._conn.execute(f"DROP INDEX {INDEX}")
    catalog.close()

    reopened = Catalog(tmp_path / "db")
    try:
        names = {
            row["name"]
            for row in reopened._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }
        plan = _plan(reopened)
    finally:
        reopened.close()
    assert INDEX in names, "reopening an existing catalog did not create the index"
    assert "SCAN doc_grams" not in plan, f"a reopened catalog still scans: {plan}"


# -- the measurement, which is the observable ---------------------------------


def test_the_walk_stays_proportional_to_the_document() -> None:
    """A 5.9× corpus must not cost more work: the bound is the document's own grams."""
    measured = probe.measure_grams_walk()
    small, large = (measured["sizes"][str(n)] for n in probe.GRAM_WALK_SIZES)

    assert measured["corpus_ratio"] > 3, (
        f"the two corpora are too close to prove anything: {measured['corpus_ratio']}"
    )
    assert small["target_grams"] == large["target_grams"], (
        "the target document changed size between the corpora, so the comparison is void"
    )
    assert measured["walk_ratio"] < 1.5, (
        f"the delete spent {measured['walk_ratio']}× the work on "
        f"{measured['corpus_ratio']}× the corpus — the walk is bounded by the table"
    )
    assert measured["the_walk_is_bounded_by_the_document"] is True


@pytest.mark.parametrize("fillers", probe.GRAM_WALK_SIZES)
def test_the_walk_is_bounded_by_the_documents_own_grams(fillers: int) -> None:
    """Every corpus plans a search and spends the same work, whatever the table holds."""
    measured = probe.measure_grams_walk()["sizes"][str(fillers)]
    assert measured["uses_an_index"] is True, measured["plan"]
    assert measured["grams_in_table"] > measured["target_grams"], (
        "the fixture is not exercising a corpus larger than the document"
    )
    assert measured["vm_steps"] <= 10, (
        f"{measured['vm_steps']} VM steps for a {measured['target_grams']}-gram document "
        f"in a {measured['grams_in_table']}-row table"
    )


def test_the_committed_artifact_records_the_bounded_walk() -> None:
    """The artifact's figure is re-measured here; a stale claim is not evidence."""
    if not ARTIFACT.exists():
        pytest.skip("results-compact-rebuild.json has not been generated")
    committed = json.loads(ARTIFACT.read_text(encoding="utf-8"))["grams_walk"]
    fresh = probe.measure_grams_walk()
    assert committed["the_walk_is_bounded_by_the_document"] is True
    assert fresh["the_walk_is_bounded_by_the_document"] is True
    for size in probe.GRAM_WALK_SIZES:
        stored = committed["sizes"][str(size)]
        now = fresh["sizes"][str(size)]
        assert stored["uses_an_index"] == now["uses_an_index"], size
        assert stored["target_grams"] == now["target_grams"], size
        assert stored["plan"] == now["plan"], size


# -- behaviour: the fix may not change what a delete does ----------------------


def test_a_delete_removes_that_documents_grams_and_no_others(
    tmp_path: pathlib.Path,
) -> None:
    catalog, target = _catalog_with(tmp_path, 3)
    try:
        before_total = _grams(catalog)
        before_target = _grams(catalog, target)
        assert before_target > 0, "the target document has no grams to delete"
        filler_rows = [
            (row["doc_id"], _grams(catalog, row["doc_id"]))
            for row in catalog._conn.execute(
                "SELECT doc_id FROM documents WHERE path LIKE 'filler-%'"
            )
        ]
        assert catalog.delete("target.txt") == 1
        assert _grams(catalog, target) == 0, "the deleted document kept its grams"
        assert _grams(catalog) == before_total - before_target, (
            "the delete removed rows that did not belong to the deleted document"
        )
        for doc_id, count in filler_rows:
            assert _grams(catalog, doc_id) == count, (
                f"filler {doc_id} lost grams to another document's delete"
            )
    finally:
        catalog.close()


def test_deleting_an_absent_path_touches_nothing(tmp_path: pathlib.Path) -> None:
    catalog, _ = _catalog_with(tmp_path, 2)
    try:
        before = _grams(catalog)
        assert catalog.delete("never-added.txt") == 0
        assert _grams(catalog) == before
    finally:
        catalog.close()


def test_a_short_query_still_answers_from_the_grams_after_a_delete(
    tmp_path: pathlib.Path,
) -> None:
    """The gram index's reason to exist is unchanged: a 1–2 character query, no blob read."""
    catalog, _ = _catalog_with(tmp_path, 2)
    try:
        catalog.delete("target.txt")
        hits = catalog.search("he", limit=50)
        assert hits, "a two-character query stopped answering after an unrelated delete"
        assert all(h.path != "target.txt" for h in hits)
    finally:
        catalog.close()


def test_the_index_does_not_change_the_schema_version(tmp_path: pathlib.Path) -> None:
    """ADR-0028's index is not a shape change — and ADR-0029's table IS one.

    The two are different questions and this test now pins both sides of the line: the
    index added nothing an owner has to act on, so it deliberately did not bump the
    version; the recorded exception set changed what `add`/`delete` write, so it did.
    A fresh catalog therefore reports the current version, not the one the index left.
    """
    from lexora.catalog import SCHEMA_VERSION

    catalog, _ = _catalog_with(tmp_path, 1)
    try:
        version = catalog._conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()[0]
    finally:
        catalog.close()
    assert version == str(SCHEMA_VERSION), (
        f"the catalog reports schema {version}, the module {SCHEMA_VERSION}"
    )
    # v5: the document row carries the blob's two byte numbers (the LEFT JOIN in `stats()`).
    assert version == "5", f"the carried byte columns are a shape change: expected 5, got {version}"
    assert sqlite3.sqlite_version_info >= (3, 8, 0)

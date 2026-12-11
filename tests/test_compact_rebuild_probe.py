"""The compact-rebuild probe, and the claim it is allowed to make.

What the rebuild **costs** is measured here too — one verified blob read per live document —
because the artifact this file used to cite for that figure (`benchmarks/results-compact.json`)
is produced by PR #73 and is not in the tree while that PR is open. This file is about the other half of the decision, which is
not a timing: what would **skipping** it change? The answer is in `benchmarks/results-compact-rebuild.json`, and these
tests are what keep the answer true — a measurement nobody re-checks is a claim with a date on
it, which is exactly what this project's benchmark rule forbids.

The three facts that make the rebuild a repair rather than a requirement, each with the test
that would go red if it stopped holding:

* `_unindex` removes the FTS row itself on the happy path, so nothing is stale to repair
  (`test_the_happy_path_leaves_no_stale_posting`);
* when the blob is already gone the row survives, but `search()` joins on live rows, so it
  cannot be returned (`test_a_stale_posting_is_never_returned`);
* `documents.doc_id` is `AUTOINCREMENT`, so a stale rowid is never adopted by a later document
  and cannot answer a query that document does not match
  (`test_a_stale_rowid_is_never_reused_by_a_later_document`).
"""

from __future__ import annotations

import json
import pathlib
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "benchmarks"))

import compact_rebuild_probe as probe  # noqa: E402  (path insertion must come first)

from lexora.catalog import Catalog  # noqa: E402

ARTIFACT = REPO / "benchmarks" / "results-compact-rebuild.json"


def _stale(catalog: Catalog, dead_ids: list[int]) -> list[int]:
    return [r for r in probe._all_fts_rowids(catalog) if r in dead_ids]


@pytest.fixture()
def catalog(tmp_path: pathlib.Path) -> Catalog:
    c = Catalog(tmp_path / "db", create=True)
    yield c
    c.close()


def test_the_happy_path_leaves_no_stale_posting(tmp_path: pathlib.Path) -> None:
    """`_unindex` already removes the row, so there is nothing for the rebuild to repair."""
    for scenario in ("supersede", "delete"):
        c, dead_ids, _ = probe._build(tmp_path / scenario, scenario)
        try:
            assert _stale(c, dead_ids) == [], (
                f"{scenario}: a dead document is still in the index before any compaction"
            )
        finally:
            c.close()


def test_a_blob_lost_before_the_delete_leaves_one_stale_posting(
    tmp_path: pathlib.Path,
) -> None:
    """The scenario is not vacuous: without the blob, `_unindex` cannot name the row to delete."""
    c, dead_ids, lost_rel = probe._build(tmp_path / "lost", "blob_lost_then_delete")
    try:
        assert lost_rel is not None
        assert _stale(c, dead_ids) == dead_ids
    finally:
        c.close()


def test_a_stale_posting_is_never_returned(tmp_path: pathlib.Path) -> None:
    """The join on live rows is what makes a stale posting unobservable in an answer."""
    c, dead_ids, _ = probe._build(tmp_path / "lost", "blob_lost_then_delete")
    try:
        assert _stale(c, dead_ids) == dead_ids, "the fixture did not produce a stale posting"
        assert [h.path for h in c.search("zebra")] == [], (
            "a query only the deleted document matches returned it"
        )
        assert [h.path for h in c.search("yak")] == ["keep.txt"]
    finally:
        c.close()


def test_a_stale_rowid_is_never_reused_by_a_later_document(tmp_path: pathlib.Path) -> None:
    """`AUTOINCREMENT` is the second half of why the join is enough, so it is pinned."""
    c, dead_ids, _ = probe._build(tmp_path / "lost", "blob_lost_then_delete")
    try:
        stale_id = dead_ids[0]
        fresh = c.add("later.txt", b"a quiet yak returns to the ridge " * 20, title="Later")
        assert fresh.doc_id != stale_id, "a new document took a stale posting's rowid"
        # The stale posting still exists and still matches nothing that is live.
        assert stale_id in probe._all_fts_rowids(c)
        assert [h.path for h in c.search("heron")] == []
        assert [h.path for h in c.search("ridge")] == ["keep.txt", "later.txt"]
    finally:
        c.close()


@pytest.mark.parametrize("scenario", probe.SCENARIOS)
def test_skipping_the_rebuild_changes_no_answer(scenario: str) -> None:
    """The measurement the decision rests on, re-run rather than quoted."""
    result = probe.measure(scenario)
    assert result["answers_identical_skip_vs_before"] is True, (
        f"{scenario}: skipping the rebuild changed an answer"
    )
    assert result["answers_identical_skip_vs_rebuild"] is True, (
        f"{scenario}: the shipped rebuild and a skipped one disagree"
    )


@pytest.mark.parametrize("scenario", probe.SCENARIOS)
def test_the_rebuild_reclaims_exactly_the_rows_unindex_could_not(scenario: str) -> None:
    """The rebuild's observable effect is bytes, and only where `_unindex` failed."""
    result = probe.measure(scenario)
    expected = 1 if scenario == "blob_lost_then_delete" else 0
    assert result["rebuild_removed_rows"] == expected
    assert result["after_compact_with_rebuild"]["stale_fts_rowids"] == []


def test_a_rowid_is_not_reused_after_a_compaction_that_skipped_the_rebuild() -> None:
    """The other half of why a stale posting is harmless: the id it holds never comes back.

    A tombstone keeps its `doc_id` until `compact()` deletes the row, so the reuse only
    becomes possible after a compaction — and a compaction whose rebuild was skipped leaves
    the posting behind. If the next `add()` took that id, the stale posting would answer for
    a document that does not contain the word; `AUTOINCREMENT` is what forbids it.
    """
    result = probe.measure_rowid_reuse()
    assert result["stale_rowids_before_the_add"], "the fixture did not leave a stale posting"
    assert result["new_doc_id_collides_with_a_stale_rowid"] is False
    assert result["zebra_answer"] == [], (
        "a document that does not contain 'zebra' answered for it"
    )


def test_the_committed_artifact_matches_a_fresh_run() -> None:
    """A committed result that a re-run disagrees with is a stale claim, not evidence."""
    if not ARTIFACT.exists():
        pytest.skip("results-compact-rebuild.json has not been generated")
    committed = json.loads(ARTIFACT.read_text(encoding="utf-8"))
    fresh = {name: probe.measure(name) for name in probe.SCENARIOS}
    for name, measured in fresh.items():
        stored = committed["scenarios"][name]
        for key in ("stale_fts_rowids",):
            assert stored["after_compact_skipping_rebuild"][key] == \
                measured["after_compact_skipping_rebuild"][key], (
                f"{name}: {key} in the artifact disagrees with a fresh run"
            )
        assert stored["answers_identical_skip_vs_before"] == \
            measured["answers_identical_skip_vs_before"]
        assert stored["rebuild_removed_rows"] == measured["rebuild_removed_rows"]


# -- the shipped policy, measured rather than quoted ---------------------------
#
# Everything above measures the COUNTERFACTUAL: force the rebuild off, see what skipping
# would change. That justified making the rebuild conditional, but it cannot tell whether
# the shipped `compact()` does it — a compaction that rebuilt unconditionally would leave
# every counterfactual figure above identical. These tests run `compact()` as shipped.

EXPECTED_REBUILD = {"supersede": False, "delete": False, "blob_lost_then_delete": True}


@pytest.mark.parametrize("scenario", probe.SCENARIOS)
def test_the_shipped_compaction_rebuilds_only_where_it_must(scenario: str) -> None:
    """The policy the measurement licenses, checked against the code that ships it."""
    result = probe.measure_shipped(scenario)

    assert result["index_rebuilt"] is EXPECTED_REBUILD[scenario], (
        f"{scenario}: compact() reported index_rebuilt={result['index_rebuilt']} where the "
        f"measurement says {EXPECTED_REBUILD[scenario]}"
    )
    assert result["blobs_verified"] is result["index_rebuilt"], (
        f"{scenario}: the report says it verified blobs it did not decode, or the reverse"
    )
    assert result["report"]["stale_postings"] == result["stale_postings_before_compact"], (
        f"{scenario}: the report's stale_postings disagrees with the index it measured"
    )
    assert result["stale_postings_after_compact"] == 0, (
        f"{scenario}: a compaction left a posting for a document that is no longer live"
    )
    assert result["answers_identical_to_before"] is True, (
        f"{scenario}: the shipped compaction changed an answer"
    )


@pytest.mark.parametrize("scenario", ("supersede", "delete"))
def test_a_healthy_compaction_pays_no_blob_decode(scenario: str) -> None:
    """Skipping the rebuild is only worth anything if it costs nothing — count the decodes."""
    result = probe.measure_shipped(scenario)

    assert result["live_documents"] >= 1, "the fixture has no live document to decode"
    assert result["index_rebuilt"] is False
    assert result["blobs_verified"] is False, (
        f"{scenario}: a healthy compaction claimed to have verified {result['live_documents']} "
        "live blobs it never read"
    )


@pytest.mark.parametrize("scenario", probe.SCENARIOS)
def test_verify_true_rebuilds_even_a_healthy_store(scenario: str) -> None:
    """`verify=True` is the store-integrity check: it must not be skipped because nothing is stale."""
    result = probe.measure_shipped(scenario, verify=True)
    assert result["index_rebuilt"] is True
    assert result["blobs_verified"] is True
    assert result["answers_identical_to_before"] is True


@pytest.mark.parametrize("scenario", probe.SCENARIOS)
def test_the_cost_of_a_rebuild_is_one_read_per_live_document(scenario: str) -> None:
    """The cost side, measured rather than quoted: a rebuild re-decodes the live corpus.

    `blob_decodes` counts the verified reads the compaction actually makes, so the figure
    cannot drift from the behaviour — and the healthy path's count is what skipping buys.
    """
    plain = probe.measure_shipped(scenario)
    verified = probe.measure_shipped(scenario, verify=True)

    assert plain["blob_decodes"] == (plain["live_documents"] if plain["index_rebuilt"] else 0), (
        f"{scenario}: a compaction that rebuilt decoded {plain['blob_decodes']} blobs for "
        f"{plain['live_documents']} live documents"
    )
    assert verified["blob_decodes"] == verified["live_documents"], (
        f"{scenario}: verify=True decoded {verified['blob_decodes']} blobs for "
        f"{verified['live_documents']} live documents"
    )


def test_the_shipped_policy_matches_the_counterfactual() -> None:
    """The report must agree with the measurement that licenses it, scenario by scenario."""
    for scenario in probe.SCENARIOS:
        simulated = probe.measure(scenario)
        shipped = probe.measure_shipped(scenario)
        predicted = bool(simulated["after_compact_skipping_rebuild"]["stale_fts_rowids"])
        assert shipped["index_rebuilt"] is predicted, (
            f"{scenario}: the counterfactual predicted rebuild={predicted}, "
            f"the shipped compaction did {shipped['index_rebuilt']}"
        )


def test_the_committed_artifact_records_the_shipped_report() -> None:
    """The artifact is the claim; a re-run that disagrees with it means the claim is stale."""
    if not ARTIFACT.exists():
        pytest.skip("results-compact-rebuild.json has not been generated")
    committed = json.loads(ARTIFACT.read_text(encoding="utf-8"))
    assert "shipped" in committed, "the artifact predates the shipped-policy measurement"
    for scenario in probe.SCENARIOS:
        fresh = probe.measure_shipped(scenario)
        stored = committed["shipped"][scenario]
        for key in ("index_rebuilt", "blobs_verified", "stale_postings_before_compact",
                    "stale_postings_after_compact", "answers_identical_to_before",
                    "live_documents", "blob_decodes"):
            assert stored[key] == fresh[key], (
                f"{scenario}: artifact {key}={stored[key]!r} but a fresh run says "
                f"{fresh[key]!r}"
            )
        assert stored["report"] == fresh["report"], (
            f"{scenario}: the artifact's compact() report disagrees with a fresh run"
        )
    assert committed["conclusion"]["shipped_index_rebuilt"] == {
        name: probe.measure_shipped(name)["index_rebuilt"] for name in probe.SCENARIOS
    }

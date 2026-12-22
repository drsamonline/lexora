"""ADR-0029 decides whether coverage is recorded or re-derived; this holds it to its evidence.

The decision is a trade: the derived walk costs ~15 SQLite VM steps per live document on
**every short query**, and the recorded exception set costs two statements per document
**write**. Neither number is allowed to live only in prose — the artifact is recomputed and
the ADR is read against it, the way ADR-0025 and ADR-0026 are.

The test that matters most is the differential one. An exception set that disagrees with the
truth is not a slow query, it is a silent wrong answer: a document that lost its grams would
stop being found by a one- or two-character search and nothing would say so. So the two arms
are compared in every state a catalog can be in — covered, one uncovered, uncovered then
deleted, and a document the trigram index never held — and the test proves it can go red by
building the disagreement on purpose.
"""

from __future__ import annotations

import json
import pathlib
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "benchmarks"))

import gram_coverage_probe as probe  # noqa: E402  (path insertion must come first)

ARTIFACT = REPO / "benchmarks" / "results-gram-coverage.json"
ADR = REPO / "docs" / "ADR" / "ADR-0029-gram-coverage-recorded-or-derived.md"

pytestmark = pytest.mark.skipif(
    not ARTIFACT.exists(), reason="results-gram-coverage.json has not been generated"
)


@pytest.fixture(scope="module")
def artifact() -> dict:
    return json.loads(ARTIFACT.read_text(encoding="utf-8"))["coverage"]


def _small_catalog(tmp_path: pathlib.Path):
    """Two documents, both trigram-tokenised, with the candidate's table installed."""
    from lexora.catalog import Catalog

    catalog = Catalog(tmp_path / "db", create=True)
    catalog.add("one.txt", b"alpha beta gamma delta one\n", title="One", tokenizer="trigram")
    catalog.add("two.txt", b"epsilon zeta eta theta two\n", title="Two", tokenizer="trigram")
    conn = catalog._conn
    conn.execute(probe.GAP_SCHEMA)
    for row in conn.execute("SELECT doc_id FROM documents").fetchall():
        probe.reconcile(conn, row["doc_id"])
    return catalog


def test_the_probe_still_measures_both_arms_at_every_size(monkeypatch, tmp_path) -> None:
    """A probe that stopped measuring one arm would leave the ADR quoting a column nobody checks."""
    monkeypatch.setattr(probe, "UNCOVERED_WALK_SIZES", (2, 16))
    arms = probe.measure_coverage_arms(root=tmp_path)
    assert set(arms["sizes"]) == {"2", "16"}
    for label, size in arms["sizes"].items():
        for arm in ("derived", "recorded"):
            assert size["covered"][arm]["vm_steps"] > 0, f"{arm} measured nothing at {label}"
            assert size["covered"][arm]["plan"], f"{arm} recorded no plan at {label}"
        assert size["write_cost"]["per_write_vm_steps"] > 0


def test_the_two_arms_agree_in_every_state_the_catalog_can_be_in(artifact) -> None:
    """The differential oracle: the exception set may not disagree with the truth, ever."""
    assert artifact["the_two_arms_agree_in_every_state"] is True
    for label, size in artifact["sizes"].items():
        for state, values in size["states"].items():
            assert values["derived"] == values["recorded"], (
                f"the recorded set and the derived walk disagree in state {state!r} at {label} "
                "live documents — that is a silent wrong answer, not a slow query"
            )
        assert size["covered"]["agree"] and size["one_uncovered"]["agree"], label


def test_the_disagreement_this_guards_against_is_reachable(tmp_path) -> None:
    """Prove the oracle can go red: an unreconciled gap is exactly the failure it prices.

    A write path that drops a document's grams and forgets to reconcile leaves the recorded
    set empty while the truth has one uncovered document. If this test ever stops failing to
    notice that, the differential test above is decoration.

    Since schema v4 the miss has to be built at the statement, not at `_grams_delete` — that
    method reconciles now, which is the whole point of the change. So the drop goes through
    `GRAMS_DELETE_SQL` itself: the SQL a forgetting path would run, without the call that
    keeps the set true.
    """
    from lexora.catalog import GRAMS_DELETE_SQL

    catalog = _small_catalog(tmp_path)
    try:
        conn = catalog._conn
        victim = conn.execute(
            "SELECT doc_id FROM documents WHERE path = 'one.txt'"
        ).fetchone()[0]
        conn.execute(GRAMS_DELETE_SQL, (victim,))  # the write, minus the reconcile
        limit = 3
        derived = probe._derived_ids(conn, limit)
        recorded = probe._recorded_ids(conn, limit)
        assert derived == [victim], "the derived walk is the truth here"
        assert recorded == [], "the unreconciled set does not know yet"
        assert derived != recorded, "the oracle would have stayed green on a silent miss"

        catalog._reconcile_gram_gap(victim)        # the call the design obliges
        assert probe._recorded_ids(conn, limit) == derived
    finally:
        catalog.close()


def test_a_deleted_document_leaves_the_exception_set(tmp_path) -> None:
    """The other direction: a row left behind would report a dead document as uncovered."""
    catalog = _small_catalog(tmp_path)
    try:
        conn = catalog._conn
        victim = conn.execute(
            "SELECT doc_id FROM documents WHERE path = 'one.txt'"
        ).fetchone()[0]
        catalog._grams_delete(victim)
        probe.reconcile(conn, victim)
        assert probe._recorded_ids(conn, 3) == [victim]

        catalog.delete("one.txt")
        probe.reconcile(conn, victim)
        assert probe._recorded_ids(conn, 3) == []
        assert probe._derived_ids(conn, 3) == []
    finally:
        catalog.close()


def test_the_recorded_read_is_not_bounded_by_the_corpus_and_the_derived_one_is(
    artifact,
) -> None:
    """The claim the decision rests on, pinned to the artifact rather than to a comment."""
    assert artifact["corpus_ratio"] > 10, "the sizes must actually separate the two arms"
    assert artifact["the_derived_walk_is_bounded_by_the_corpus"] is True
    assert artifact["derived_ratio"] > 3, artifact["derived_ratio"]
    assert artifact["the_recorded_read_is_not"] is True
    assert artifact["recorded_ratio"] < 1.5, artifact["recorded_ratio"]
    first, last = artifact["recorded_vm_steps_at_both_ends"]
    assert first == last, f"the recorded read moved with the corpus ({first} → {last})"


def test_the_write_price_is_small_against_the_write_that_already_happens(artifact) -> None:
    """54 steps is only affordable because a document write already spends ~1,661."""
    for label, size in artifact["sizes"].items():
        cost = size["write_cost"]
        assert cost["per_write_vm_steps"] == (
            cost["clear_vm_steps"] + cost["reconcile_vm_steps"]
        ), label
        assert cost["existing_write_vm_steps"] > cost["per_write_vm_steps"] * 10, (
            f"{label}: the reconcile is not small against the write it rides on"
        )
        assert cost["reconcile_percent_of_existing_write"] < 10.0, label


def test_the_adr_quotes_the_artifact_and_not_the_other_way_round(artifact) -> None:
    """The claims gate for ADR-0029: re-running the probe must force a re-read of the prose."""
    text = ADR.read_text(encoding="utf-8")
    last = artifact["sizes"][max(artifact["sizes"], key=int)]
    assert f"{artifact['steps_per_live_document_derived']:.2f}" in text, (
        "ADR-0029 does not quote the derived walk's steps per live document"
    )
    assert f"{last['covered']['derived']['vm_steps']:,}" in text, (
        "ADR-0029 does not quote the derived walk's cost at the largest corpus"
    )
    assert f"{last['covered']['recorded']['vm_steps']}" in text, (
        "ADR-0029 does not quote the recorded read's cost"
    )
    assert f"{last['write_cost']['per_write_vm_steps']}" in text, (
        "ADR-0029 does not quote the reconcile's price"
    )
    assert f"{last['write_cost']['existing_write_vm_steps']:,}" in text, (
        "ADR-0029 does not quote the write the reconcile rides on"
    )
    assert f"{artifact['corpus_ratio']:.2f}×" in text, (
        "ADR-0029 does not quote the corpus ratio the two arms are compared across"
    )

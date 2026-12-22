"""The gram-index probe, and the ADR that quotes it, must not drift apart.

`benchmarks/results-gram-index.json` exists because the number it replaces did not: the "5× the
stored payload" figure in the CHANGELOG came from a generator nobody committed, so it could not
be re-derived, checked or corrected — and when it was finally measured properly it turned out to
be one point on a curve that runs from 3.32× to 13.72× (ADR-0025).

Two guards here. The probe still runs and still writes the shape the ADR reads; and the ADR's
table still matches the committed artifact, so a re-run that moves a number cannot leave the
document claiming the old one. The second is the one that matters: prose is not recomputed.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "benchmarks"))

import gram_index_probe as probe  # noqa: E402  (path insertion must come first)

ARTIFACT = REPO / "benchmarks" / "results-gram-index.json"
ADR = REPO / "docs" / "ADR" / "ADR-0025-gram-index-layout.md"

pytestmark = pytest.mark.skipif(
    not ARTIFACT.exists(), reason="results-gram-index.json has not been generated"
)


@pytest.fixture(scope="module")
def artifact() -> dict:
    return json.loads(ARTIFACT.read_text(encoding="utf-8"))


def test_the_probe_still_runs_and_measures_every_layout(monkeypatch, tmp_path) -> None:
    """A probe that stopped measuring a layout would leave the ADR quoting a column nobody checks."""
    monkeypatch.setattr(probe, "SHAPES", (("tiny", 2, 200),))
    out = tmp_path / "r.json"
    assert probe.main(["--out", str(out)]) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    shape = doc["shapes"]["tiny"]
    assert set(shape["layouts"]) == set(probe.VARIANTS)
    for name, data in shape["layouts"].items():
        assert data["rows"] > 0, f"{name} measured nothing"
        assert data["bytes"] > 0, f"{name} has no pages — dbstat did not report"


def test_the_artifact_covers_the_shapes_the_adr_tabulates(artifact) -> None:
    assert set(artifact["shapes"]) == {label for label, _, _ in probe.SHAPES}
    for label, shape in artifact["shapes"].items():
        assert shape["gram_doc_pairs"] > 0, label
        assert shape["stored_payload_bytes_zstd9"] > 0, label


def test_the_adr_quotes_the_artifact_and_not_the_other_way_round(artifact) -> None:
    """Every ratio the ADR prints must be the one in the JSON, to two decimal places.

    This is the claims gate for ADR-0025. Re-running the probe and committing a new artifact
    without re-reading the ADR turns this red, which is the entire point.
    """
    text = ADR.read_text(encoding="utf-8")
    for label, shape in artifact["shapes"].items():
        current = shape["current_vs_stored_payload"]
        best = shape["best_packing_vs_stored_payload"]
        assert f"{current:.2f}×" in text, (
            f"ADR-0025 does not quote {current:.2f}× (the current layout's cost for {label}); "
            "the artifact moved and the prose did not"
        )
        assert f"{best:.2f}×" in text, (
            f"ADR-0025 does not quote {best:.2f}× (the best packing for {label})"
        )
    # the three headline costs, spelled out rather than derived, because they are the finding
    assert "3.32×" in text and "6.92×" in text and "13.72×" in text


def test_the_hashing_finding_is_still_true(artifact) -> None:
    """The ADR's central claim: packing the gram saves a sixth at best. If that ever inverts,
    the decision to keep the layout needs re-reading, not the test."""
    for label, shape in artifact["shapes"].items():
        layouts = shape["layouts"]
        assert layouts["c_hash4"]["vs_current"] < 1.5, (
            f"hashing bought {layouts['c_hash4']['vs_current']}× on {label} — more than the ADR "
            "says, so ADR-0025's decision needs re-reading"
        )


def test_the_single_document_case_still_disfavours_the_inverted_index(artifact) -> None:
    """ADR-0025's second finding: postings lose on one document, win on a shared vocabulary."""
    single = artifact["shapes"]["one-document-20k"]["layouts"]
    assert single["d_posting32"]["vs_current"] < 1.0, (
        "the inverted index no longer loses on a single document — re-read ADR-0025 before "
        "quoting the 0.76× row"
    )
    corpus = artifact["shapes"]["small-corpus-50x4k"]["layouts"]
    assert corpus["d_posting32"]["vs_current"] > 1.5


# --- ADR-0028's half: what the delete's index costs in pages -----------------------------------

ADR_0028 = REPO / "docs" / "ADR" / "ADR-0028-grams-delete-index.md"


def test_the_index_cost_is_measured_for_every_shape(artifact) -> None:
    """ADR-0028 said the index "costs space" and stopped there. Every shape now carries a number."""
    for label, shape in artifact["shapes"].items():
        cost = shape["index_cost"]
        assert cost["table_bytes"] > 0, label
        assert cost["index_bytes"] > 0, f"{label}: dbstat reported no pages for the index"
        assert cost["grams_rows"] == shape["layouts"]["a_current"]["rows"], label
        assert 0 < cost["index_percent_of_table"] < 100, label
        assert "USING COVERING INDEX doc_grams_by_doc" in cost["delete_plan"], (
            f"{label}: the measured statement no longer uses the index ADR-0028 adds"
        )


def test_the_index_cost_is_the_stable_half_of_the_probe() -> None:
    """The layout half is not reproducible; this half is, and the difference is why it is measured.

    `grams_of` returns a set, so insertion order follows the process hash seed and reaches SQLite's
    page fill — the same 5,636 rows measure 77,824 B under one seed and 81,920 B under another
    (2026-12-13). `measure_index_cost` sorts its pairs, so the same rows measure the same pages.
    A test, not a comment, because a comment is what let the first version of this drift.
    """
    script = (
        "import sys; sys.path.insert(0, 'benchmarks');"
        "import gram_index_probe as p;"
        "print(p.measure_index_cost(1, 2000)['index_bytes'])"
    )
    seen = set()
    for seed in ("0", "1", "2"):
        env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONPATH="src")
        out = subprocess.run([sys.executable, "-c", script], cwd=REPO, env=env,
                             capture_output=True, text=True, check=True)
        seen.add(out.stdout.strip())
    assert len(seen) == 1, f"index_cost moved with the hash seed: {sorted(seen)}"


def test_the_layout_half_is_reproducible_too() -> None:
    """The layout half was the unstable one, and it is now measured like the index half.

    `grams_of` returns a set, so insertion order followed the process hash seed and reached
    SQLite's page fill: on the 50-document shape the same 22,464 pairs measured 1,495,040 B under
    seeds 0/2/3 and 1,499,136 B under seed 1 (2026-12-14), i.e. 6.68x and 6.70x the payload from
    one process to the next. `measure_shape` sorts its pairs now, so ADR-0025's three ratios are a
    property of the data rather than of the interpreter's hash seed. The 50-document shape is the
    one measured here because it is the shape that actually moved: a 10 x 500 shape came out
    identical under every seed and would have passed the mutation test the guard exists for.
    """
    script = (
        "import sys; sys.path.insert(0, 'benchmarks');"
        "import gram_index_probe as p;"
        "print(p.measure_shape(50, 4000)['layouts']['a_current']['bytes'])"
    )
    seen = set()
    for seed in ("0", "1", "2"):
        env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONPATH="src")
        out = subprocess.run([sys.executable, "-c", script], cwd=REPO, env=env,
                             capture_output=True, text=True, check=True)
        seen.add(out.stdout.strip())
    assert len(seen) == 1, f"the layout bytes moved with the hash seed: {sorted(seen)}"


def test_the_artifact_layout_has_not_drifted(artifact) -> None:
    """The index half has had this guard since ADR-0028; the layout half had none.

    `test_the_adr_quotes_the_artifact_and_not_the_other_way_round` compares the ADR to the JSON, so
    a probe that moved under a document that did not is caught — but the two can go stale TOGETHER
    and stay green, which is what the layout half did for weeks before the hash-seed finding. So
    one shape is re-measured here and compared to the committed bytes, the same way
    `test_the_artifact_index_cost_has_not_drifted` does for the index. Bytes are page-granular, so
    the tolerance is one page (4096 B). The 50-document shape is the one measured because it is the
    one that actually moved under PYTHONHASHSEED (see the test above).
    """
    measured = probe.measure_shape(50, 4_000)["layouts"]["a_current"]
    recorded = artifact["shapes"]["small-corpus-50x4k"]["layouts"]["a_current"]
    assert measured["rows"] == recorded["rows"], (
        f"the shape now holds {measured['rows']} gram/doc rows where the artifact says "
        f"{recorded['rows']} — the probe's shape moved, not the layout"
    )
    assert abs(measured["bytes"] - recorded["bytes"]) <= 4096, (
        f"the layout now costs {measured['bytes']} B where the artifact says "
        f"{recorded['bytes']} B — re-run the probe and re-read ADR-0025"
    )


def test_the_artifact_index_cost_has_not_drifted(artifact) -> None:
    """Re-measure one shape and compare. Bytes are page-granular, so the tolerance is one page."""
    measured = probe.measure_index_cost(1, 20_000)
    recorded = artifact["shapes"]["one-document-20k"]["index_cost"]
    assert abs(measured["index_percent_of_table"] - recorded["index_percent_of_table"]) <= 2.0, (
        f"the index now costs {measured['index_percent_of_table']}% of the table where the artifact "
        f"says {recorded['index_percent_of_table']}% — re-run the probe and re-read ADR-0028"
    )
    assert abs(measured["index_bytes"] - recorded["index_bytes"]) <= 4096 * 2


def test_the_adr_quotes_the_measured_index_cost(artifact) -> None:
    """ADR-0028's consequence bullet must print the artifact's own percentages."""
    text = ADR_0028.read_text(encoding="utf-8")
    for label, shape in artifact["shapes"].items():
        pct = shape["index_cost"]["index_percent_of_table"]
        assert f"{pct:.2f} %" in text, (
            f"ADR-0028 does not quote {pct:.2f} % (the index's cost for {label}) — the artifact "
            "moved and the prose did not"
        )


# --- ADR-0028's other half: what a SHORT QUERY costs -----------------------------------------


def test_the_lookup_walk_is_in_the_artifact(artifact) -> None:
    """ADR-0028's index half was measured; the read path it accelerated was not. It is now."""
    lookup = artifact["lookup"]
    assert lookup["gram"] == probe.LOOKUP_GRAM
    assert set(lookup["sizes"]) == {str(n) for n in probe.LOOKUP_WALK_SIZES}
    for label, size in lookup["sizes"].items():
        assert size["posting_rows"] == 1, f"{label}: the measured gram is not a one-document gram"
        for arm in ("before", "after"):
            assert size[arm]["rows"] == 1, f"{label}/{arm}: the lookup found nothing"
            assert size[arm]["vm_steps"] > 0, f"{label}/{arm}: no work was counted"
            assert size[arm]["plan"], f"{label}/{arm}: no plan was recorded"


def test_the_short_query_is_bounded_by_the_gram_and_not_by_the_corpus(artifact) -> None:
    """The finding, held as a number: a one-document gram costs the same in a big corpus.

    The before arm is the statement as it shipped — a plain `JOIN`, which let SQLite drive from
    `documents_live` and walk every live document. It grew ×14.15 over a ×21.67 corpus, so the
    test would fail if the hint were dropped and would have failed before it was added.
    """
    lookup = artifact["lookup"]
    assert lookup["corpus_ratio"] > 3, "the corpora are not far enough apart to measure a slope"
    assert lookup["after_ratio"] < 1.5, (
        f"the shipped lookup now costs ×{lookup['after_ratio']} over a ×"
        f"{lookup['corpus_ratio']} corpus — it is walking the corpus again"
    )
    assert lookup["before_ratio"] > 3, (
        f"the old join only cost ×{lookup['before_ratio']} — the comparison arm no longer "
        "demonstrates the defect, so re-read ADR-0028 before quoting it"
    )
    assert lookup["the_shipped_lookup_is_bounded_by_the_gram"] is True


def test_the_shipped_statement_is_the_one_that_is_planned(tmp_path) -> None:
    """`GRAMS_LOOKUP_SQL` is what `_gram_rowids` runs, and it drives from `doc_grams`.

    This is the mutation guard for the hint: write the join with `JOIN` instead of `CROSS JOIN`
    and the first step becomes `SEARCH d USING COVERING INDEX documents_live`, so the assertion
    fails on the plan rather than on a timing. A copy of the SQL here would stay green if the
    shipped one changed, which is why it is imported.
    """
    from lexora.catalog import GRAMS_LOOKUP_SQL, Catalog

    catalog = Catalog(tmp_path / "db", create=True)
    try:
        catalog.add("target.txt", probe.LOOKUP_TARGET_BODY.encode(), title="Target",
                    tokenizer="trigram")
        for i in range(3):
            catalog.add(f"filler-{i}.txt",
                        (probe.LOOKUP_FILLER_BODY.format(i=i) * 3).encode(), tokenizer="trigram")
        plan = " | ".join(str(row[-1]) for row in catalog._conn.execute(
            "EXPLAIN QUERY PLAN " + GRAMS_LOOKUP_SQL, (probe.LOOKUP_GRAM,)))
        assert plan.startswith("SEARCH g USING PRIMARY KEY (gram=?)"), (
            f"the shipped lookup no longer starts at the gram's primary key: {plan}"
        )
        assert plan.count("documents_live") <= 1, plan
        assert catalog._gram_rowids(probe.LOOKUP_GRAM) == {1}, (
            "the shipped statement no longer returns the one document holding the gram"
        )
        assert catalog._gram_rowids("zz") == set()
    finally:
        catalog.close()


def test_the_bare_statement_was_never_a_scan(artifact) -> None:
    """The row that raised this said `WHERE gram = ?` scanned a `WITHOUT ROWID` table. It did not.

    Both plans are recorded, so the correction is in the artifact rather than only in prose: the
    before arm's first step is a `documents_live` search, never `SCAN doc_grams`.
    """
    for label, size in artifact["lookup"]["sizes"].items():
        assert "SCAN doc_grams" not in size["before"]["plan"], label
        assert size["before"]["drives_from"] == "documents", label
        assert size["after"]["drives_from"] == "doc_grams", label


def test_the_method_runs_the_named_statement_and_not_a_copy() -> None:
    """`GRAMS_LOOKUP_SQL` is only a guard if the code path executes it.

    The plan test above plans the constant; if `_gram_rowids` ran its own copy of the same SQL,
    that test would stay green while the constant drifted away from what ships — the exact defect
    `GRAMS_DELETE_SQL` was introduced to close on the write side. So the body is read: it must
    execute the constant, and it must not carry a `SELECT` of its own.
    """
    import inspect

    from lexora.catalog import Catalog

    body = inspect.getsource(Catalog._gram_rowids)
    code = "\n".join(line.split("#")[0] for line in body.splitlines())
    assert "GRAMS_LOOKUP_SQL" in code, "_gram_rowids no longer executes the named statement"
    assert "SELECT" not in code.upper(), (
        "_gram_rowids carries SQL of its own, so the planned statement is no longer the shipped one"
    )


# --- the OTHER half of a short query: the walk that finds uncovered documents ---------------


def test_the_uncovered_walk_is_in_the_artifact(artifact) -> None:
    """The row said "measure it before deciding anything about it". This is the measurement."""
    uncovered = artifact["uncovered"]
    assert set(uncovered["sizes"]) == {str(n) for n in probe.UNCOVERED_WALK_SIZES}
    for label, size in uncovered["sizes"].items():
        for arm in ("covered", "one_uncovered"):
            before, after = size[arm]["before"], size[arm]["after"]
            assert before["vm_steps"] > 0, f"{label}/{arm}: no work was counted"
            assert after["vm_steps"] > 0, f"{label}/{arm}: no work was counted"
            assert before["plan"], f"{label}/{arm}: no plan was recorded"
            assert before["count_plan"], f"{label}/{arm}: the retired count has no plan"
        # The normal catalog is covered, so the walk finds nothing to scan.
        assert size["covered"]["after"]["rows"] == 0, label
        # One document without grams is exactly what the walk exists to find.
        assert size["one_uncovered"]["after"]["rows"] == 1, label
        assert size["one_uncovered"]["before"]["count_rows"] == 1, label


def test_the_uncovered_walk_is_bounded_by_the_corpus_and_the_count_doubled_it(artifact) -> None:
    """The finding, held as a number: a set difference cannot be indexed away, and the COUNT was
    a second walk of the same documents for a total nothing used as a total.

    Both halves matter, and they point in different directions — which is why the row asked for a
    measurement rather than a fix. The slope is unchanged (the walk is the corpus either way), and
    the work is halved (the count is gone). A test that asserted only the halving would pass a
    change that made the walk quadratic; one that asserted only the slope would pass a change that
    put the count back.
    """
    uncovered = artifact["uncovered"]
    assert uncovered["corpus_ratio"] > 3, "the corpora are not far enough apart to measure a slope"
    assert uncovered["after_ratio"] > 3, (
        f"the shipped walk now costs x{uncovered['after_ratio']} over a x"
        f"{uncovered['corpus_ratio']} corpus — if this is a plateau, the finding changed and "
        "ADR-0028 must say so"
    )
    sizes = uncovered["sizes"]
    last = sizes[str(probe.UNCOVERED_WALK_SIZES[-1])]["covered"]
    ratio = last["before"]["vm_steps"] / last["after"]["vm_steps"]
    assert 1.8 <= ratio <= 2.2, (
        f"the retired count cost x{ratio:.2f} of the walk at {probe.UNCOVERED_WALK_SIZES[-1]} "
        "fillers — it was a second walk of the same documents, so the ratio should be ~2"
    )


def test_the_short_query_runs_one_statement_and_not_two(tmp_path) -> None:
    """What ships is one statement, and since schema v4 it is a SEEK of the recorded set.

    `_gram_uncovered` used to execute `GRAMS_UNCOVERED_COUNT_SQL` and then
    `GRAMS_UNCOVERED_ROWS_SQL`, walking every live document twice. ADR-0029 replaced the walk
    with a read of `doc_gram_gap`, which is why this test now asserts two things a docstring
    cannot: the shipped read touches `doc_gram_gap` and NOT `documents`, and the derived arm
    kept as the oracle still runs exactly one statement. A source-reading test would pass a
    copy of the SQL pasted back in; a trace callback sees what SQLite was actually asked.
    """
    from lexora.catalog import Catalog

    with Catalog(tmp_path / "db", create=True) as catalog:
        catalog.add("a.txt", b"alpha beta gamma delta", tokenizer="trigram")
        shipped: list[str] = []
        oracle: list[str] = []
        try:
            catalog._conn.set_trace_callback(shipped.append)
            missing, total = catalog._gram_uncovered()
            catalog._conn.set_trace_callback(oracle.append)
            derived_missing, derived_total = catalog._gram_uncovered_derived()
        finally:
            catalog._conn.set_trace_callback(None)
    assert missing == [] and total == 0, "the catalog is covered, so nothing is uncovered"
    assert (derived_missing, derived_total) == ([], 0), "the two arms disagree on a covered catalog"
    reads = [s for s in shipped if s.lstrip().upper().startswith("SELECT")]
    assert len(reads) == 1, f"the recorded read ran {len(reads)} statements: {reads}"
    assert "doc_gram_gap" in reads[0], (
        "the shipped read is not reading the recorded set — the corpus walk is back"
    )
    assert "COUNT" not in reads[0].upper(), (
        "the retired COUNT(*) is back — it walks the live documents a second time"
    )
    assert "LIMIT" in reads[0].upper(), (
        "the read is unbounded: it must fetch LIMIT + 1 rows so a truncated answer is known"
    )
    walks = [s for s in oracle if s.lstrip().upper().startswith("SELECT")]
    assert len(walks) == 1, f"the derived oracle ran {len(walks)} statements: {walks}"


def test_the_extra_row_is_what_reports_truncation(tmp_path, monkeypatch) -> None:
    """The contract the LIMIT + 1 fetch carries: exact up to the limit, "at least" beyond it.

    Three uncovered documents and a limit of two: the caller must see two rows (so it scans two),
    a total above two (so it says the answer is partial), and `last_search_truncated is True`. Fetch
    LIMIT rows instead of LIMIT + 1 and the total equals the row count, the flag never fires, and a
    partial answer looks complete — the exact failure `last_search_truncated` exists to prevent.

    Since schema v4 "uncovered" means "recorded in `doc_gram_gap`", so the state is built the way a
    write path builds it — drop the grams, then reconcile — rather than by dropping grams alone. The
    bare drop is asserted first, because it is the silent wrong answer the design prices: the
    recorded set still says covered while the truth has three documents uncovered.
    """
    from lexora import catalog as cat_mod
    from lexora.catalog import Catalog

    monkeypatch.setattr(cat_mod, "SHORT_QUERY_SCAN_LIMIT", 2)
    with Catalog(tmp_path / "db", create=True) as catalog:
        for name, body in (("a.txt", "今天天气很好"), ("b.txt", "我们一起去"),
                           ("c.txt", "公园散步")):
            catalog.add(name, body.encode(), tokenizer="trigram")
        catalog._conn.execute("DELETE FROM doc_grams")
        stale_missing, stale_total = catalog._gram_uncovered()
        assert (stale_missing, stale_total) == ([], 0), (
            "the recorded set answered for grams it no longer holds — it is not a walk"
        )
        derived_missing, derived_total = catalog._gram_uncovered_derived()
        assert derived_total == 3, "the oracle did not see the three uncovered documents"
        for row in catalog._conn.execute("SELECT doc_id FROM documents").fetchall():
            catalog._reconcile_gram_gap(row["doc_id"])
        missing, total = catalog._gram_uncovered()
        assert len(missing) == 2, f"the limit did not bound the rows: {len(missing)}"
        assert total == 3, f"the total should be the row count beyond the limit, got {total}"
        assert catalog.search("公园") == []
        assert catalog.last_search_truncated is True


def test_the_uncovered_walk_still_plans_the_same_statements() -> None:
    """Re-measure and compare the PLAN, the rows and the halving — never the absolute steps.

    The first version of this test asserted the artifact's exact `vm_steps` and went red in CI on
    the very commit that added it: 70 steps where this sandbox measured 59, for the same statement
    on the same data. `vm_steps` is SQLite's instruction count, so it belongs to the SQLite BUILD
    and not to this repository; the lookup half's tests compare ratios for exactly that reason. What
    is portable is the plan text, the row counts, and the ratio between the two arms — and the ratio
    is the finding, so it is asserted at every size rather than at one.
    """
    measured = probe.measure_uncovered_walk()
    recorded = json.loads(ARTIFACT.read_text(encoding="utf-8"))["uncovered"]
    for label, size in measured["sizes"].items():
        rec = recorded["sizes"][label]
        assert size["covered"]["after"]["plan"] == rec["covered"]["after"]["plan"], (
            f"{label}: the shipped walk now plans {size['covered']['after']['plan']} where the "
            f"artifact plans {rec['covered']['after']['plan']} — re-read ADR-0028"
        )
        assert size["covered"]["before"]["count_plan"] == rec["covered"]["before"]["count_plan"], (
            f"{label}: the retired count's plan moved, so the probe no longer plans the statement "
            "that was retired"
        )
        assert size["covered"]["after"]["rows"] == 0, f"{label}: a covered catalog found uncovered rows"
        assert size["one_uncovered"]["after"]["rows"] == 1, f"{label}: the walk missed the one gap"
        assert size["one_uncovered"]["before"]["count_rows"] == 1, label
        before, after = size["covered"]["before"]["vm_steps"], size["covered"]["after"]["vm_steps"]
        ratio = before / max(after, 1)
        assert 1.2 <= ratio <= 3.0, (
            f"{label}: the retired pair costs x{ratio:.2f} the single read — the count was a whole "
            "extra walk of the same documents, so it must cost a substantial fraction of one; a band "
            "and not '~2', because the per-statement fixed work differs by SQLite build (CI measured "
            "x2.55 at 3 live documents where this sandbox measures x1.98)"
        )


def test_the_adr_quotes_the_measured_uncovered_walk(artifact) -> None:
    """ADR-0028's uncovered section must print the artifact's own figures, or it is prose.

    Each figure is asserted in the shape the table uses — `**N** steps`, and the before arm as
    `(count + rows)` — because a bare number is satisfied by any other cell that happens to contain
    it: the first draft of this test asserted only that `990` appeared somewhere, and `(989 + 990)`
    is somewhere. The mutation that edits the table's `after` cell to a number the artifact does not
    produce now goes red.
    """
    text = ADR_0028.read_text(encoding="utf-8")
    for label, size in artifact["uncovered"]["sizes"].items():
        before, after = size["covered"]["before"], size["covered"]["after"]
        assert f"**{after['vm_steps']:,}** steps" in text, (
            f"ADR-0028 does not quote the shipped walk's {after['vm_steps']:,} steps for the "
            f"{label}-filler corpus"
        )
        assert f"**{before['vm_steps']:,}** steps" in text, (
            f"ADR-0028 does not quote the retired pair's {before['vm_steps']:,} steps for the "
            f"{label}-filler corpus"
        )
        assert f"({before['count_vm_steps']:,} + {before['rows_vm_steps']:,})" in text, (
            f"ADR-0028 does not show the count and the rows apart ({before['count_vm_steps']:,} + "
            f"{before['rows_vm_steps']:,}) for the {label}-filler corpus"
        )
    uncovered = artifact["uncovered"]
    assert f"×{uncovered['after_ratio']}" in text, (
        f"ADR-0028 does not quote ×{uncovered['after_ratio']}, the walk's growth"
    )
    assert f"{uncovered['steps_per_live_document']} VM steps per live document" in text, (
        "ADR-0028 does not quote the per-document cost, which is the number the open question "
        "turns on"
    )

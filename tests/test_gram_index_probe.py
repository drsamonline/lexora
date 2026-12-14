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

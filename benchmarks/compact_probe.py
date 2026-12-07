#!/usr/bin/env python3
"""P3.11 — what does `compact()` cost, and is it bounded by what changed or by the corpus?

The claim this probe exists to settle: ADR-0028 made a gram DELETE cost the size of the
document and ADR-0029 made a gram WRITE cost the number of chunks, but `compact()` — the
only lossy call in the module — was never measured at all. Reading it says it removes a
handful of dead rows and then calls `_rebuild_index()`, which re-reads and re-verifies
EVERY live blob and re-tokenizes every live document to recreate the FTS tables. If that
reading is right, then compacting a catalog to remove two rows costs the whole corpus, and
that is the number the next change has to be argued against.

So this probe measures the same way the delete was measured: **by counting what is decoded**,
per document, because a count does not move with the machine, the cache or the load. Two
things are counted separately, and they answer different questions:

============================  ==========================================================
`blobs_decoded`               blobs `_read_verified_blob` returned during the call —
                              the rebuild's re-read, and the number that grows with the
                              corpus rather than with the change
`doc_grams_lists_decoded`     posting lists decoded from the gram index during the call —
                              the cost ADR-0028 and ADR-0029 spent two changes on
============================  ==========================================================

The second number is reported because the code comments claim the gram index is
*deliberately not* rebuilt here, and a claim in a comment is exactly what this project
requires an artifact for. If it is 0, the gram index is free during a compaction and the
whole cost of `compact()` is the FTS rebuild's re-read.

A `dry_run` is measured too, as the control: it removes nothing and rebuilds nothing, so if
it decodes anything at all the counter is measuring something other than the rebuild.

    python benchmarks/compact_probe.py --out benchmarks/results-compact.json
"""

from __future__ import annotations

import argparse
import json
import pathlib
import random
import sys
import tempfile
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))

from lexora.catalog import Catalog  # noqa: E402

# The same committed Zipfian pool the three other gram probes use, so every artifact in
# this directory describes one vocabulary rather than an ad-hoc generator per probe.
POOL = (
    "的一是了我不人在他有这个上们来到时大地为子中你说生国年着就那和要她出也得里后自以会家可下"
    "而过天去能对小多然于心学么之都好看起发当没成只如事把还用第样道想作种开美总从无情己面最"
    "女但现前些所同日手又又行意动方期它头经长儿回位分爱老因很给名法间斯知世什两次使身者被高已"
    "亲其进此话常与活正感"
)

#: (label, documents, characters per document) — the same shapes as the delete and write
#: probes, so the three artifacts describe the same corpora.
SHAPES = (
    ("small", 50, 300),
    ("named", 500, 1200),
)

#: How many rows the compaction is asked to remove, so the comparison is stated rather than
#: implied: one superseded version (a re-added path) and one deleted path.
DEAD_ROWS = 2


def _body(rng: random.Random, chars: int) -> str:
    """Zipfian-ish Chinese prose: common characters recur, so bigrams recur across docs."""
    weights = [1.0 / (i + 1) ** 0.9 for i in range(len(POOL))]
    return "".join(rng.choices(POOL, weights=weights, k=chars))


class _Counted:
    """Wrap one `Catalog`'s blob reader and gram statements, and count what they decode.

    The counter is installed on the INSTANCE, not on the class, so nothing in the shipped
    module changes to make the measurement possible — a probe that has to edit the code it
    measures is measuring its own edit.
    """

    def __init__(self, store: Catalog) -> None:
        self.store = store
        self.blobs_decoded = 0
        self.bytes_decoded = 0
        self.doc_grams_statements = 0
        self._orig_read = store._read_verified_blob
        self._orig_trace = None

    def __enter__(self) -> "_Counted":
        def counted(sha: str, rel: str) -> bytes:
            payload = self._orig_read(sha, rel)
            self.blobs_decoded += 1
            self.bytes_decoded += len(payload)
            return payload

        def trace(sql: str) -> None:
            if "doc_grams" in sql.lower():
                self.doc_grams_statements += 1

        self.store._read_verified_blob = counted  # type: ignore[method-assign]
        self.store._conn.set_trace_callback(trace)
        return self

    def __exit__(self, *exc: object) -> None:
        self.store._read_verified_blob = self._orig_read  # type: ignore[method-assign]
        self.store._conn.set_trace_callback(None)

    def snapshot(self) -> dict:
        return {
            "blobs_decoded": self.blobs_decoded,
            "bytes_decoded": self.bytes_decoded,
            "doc_grams_statements": self.doc_grams_statements,
        }


def _build(store: Catalog, bodies: dict[str, str]) -> None:
    for path, body in bodies.items():
        store.add(path, body.encode("utf-8"), tokenizer="trigram")


def measure_shape(docs: int, chars: int, *, seed: int = 7) -> dict:
    """One shape: build a catalog, kill DEAD_ROWS rows, and measure the compaction."""
    rng = random.Random(seed)
    root = pathlib.Path(tempfile.mkdtemp(prefix="lexora-compact-"))
    bodies = {f"doc{i:04d}.txt": _body(rng, chars) for i in range(docs)}

    with Catalog(root / "catalog", create=True) as store:
        _build(store, bodies)
        # One superseded version (re-add a path) and one tombstone (delete a path), which
        # is the smallest change a user can make that compaction has work to do for.
        store.add("doc0000.txt", _body(rng, chars).encode("utf-8"), tokenizer="trigram")
        store.delete("doc0001.txt")

        before = store.stats()
        live = store._conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(b.canonical_bytes), 0) AS canonical"
            " FROM documents d JOIN blobs b ON b.sha256 = d.blob_sha256"
            " WHERE d.deleted = 0 AND d.superseded = 0"
        ).fetchone()

        # Control first: a dry run removes nothing and must rebuild nothing.
        with _Counted(store) as dry:
            start = time.perf_counter()
            dry_report = store.compact(dry_run=True)
            dry_seconds = time.perf_counter() - start
        dry_stats = dry.snapshot()

        with _Counted(store) as real:
            start = time.perf_counter()
            report = store.compact()
            seconds = time.perf_counter() - start
        stats = real.snapshot()

        after = store.stats()

    canonical_live = int(live["canonical"] or 0)
    return {
        "documents_added": docs,
        "characters_per_document": chars,
        "dead_rows_created": DEAD_ROWS,
        "live_documents": int(live["n"]),
        "live_canonical_bytes": canonical_live,
        "dry_run": {
            "documents_removed": dry_report["documents_removed"],
            "blobs_decoded": dry_stats["blobs_decoded"],
            "bytes_decoded": dry_stats["bytes_decoded"],
            "doc_grams_statements": dry_stats["doc_grams_statements"],
            "seconds": round(dry_seconds, 4),
        },
        "compact": {
            "documents_removed": report["documents_removed"],
            "blobs_removed": report["blobs_removed"],
            "bytes_freed": report["bytes_freed"],
            "blobs_decoded": stats["blobs_decoded"],
            "bytes_decoded": stats["bytes_decoded"],
            "doc_grams_statements": stats["doc_grams_statements"],
            "seconds": round(seconds, 4),
        },
        "blobs_decoded_per_live_document": (
            round(stats["blobs_decoded"] / live["n"], 4) if live["n"] else None
        ),
        "corpus_re_read_ratio": (
            round(stats["bytes_decoded"] / canonical_live, 4) if canonical_live else None
        ),
        "documents_before": before["documents"],
        "documents_after": after["documents"],
        "live_before": before["live_documents"],
        "live_after": after["live_documents"],
    }


def measure(*, shapes: tuple[tuple[str, int, int], ...] = SHAPES, seed: int = 7) -> dict:
    """Every shape, plus the one line that summarises them."""
    rows = []
    for label, docs, chars in shapes:
        row = measure_shape(docs, chars, seed=seed)
        row["shape"] = label
        rows.append(row)
        print(
            f"{label:>6}: {row['compact']['documents_removed']} rows removed,"
            f" {row['compact']['blobs_decoded']} blobs decoded"
            f" ({row['corpus_re_read_ratio']}x the live corpus),"
            f" {row['compact']['doc_grams_statements']} doc_grams statements,"
            f" {row['compact']['seconds']}s",
            file=sys.stderr,
        )
    return {
        "probe": "compact",
        "question": "what does compact() cost — the change, or the corpus?",
        "metric": "blobs decoded and bytes decoded per live document; doc_grams statements",
        "dead_rows_per_shape": DEAD_ROWS,
        "seed": seed,
        "shapes": rows,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=pathlib.Path, help="write the artifact here")
    ap.add_argument("--quick", action="store_true", help="the small shape only")
    args = ap.parse_args(argv)

    shapes = SHAPES[:1] if args.quick else SHAPES
    artifact = measure(shapes=shapes)
    text = json.dumps(artifact, indent=2, sort_keys=True) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

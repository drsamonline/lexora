# Architecture Decision Records

Numbered decision records for LEXORA. See [../DECISIONS.md](../DECISIONS.md) for the index and open questions.

## Rules

- One file per decision: `ADR-NNNN-short-title.md` (zero-padded, sequential).
- Statuses: **Proposed → Accepted** (owner approval) **| Rejected**, or **Superseded by ADR-XXXX**.
- Accepted ADRs are immutable except for status-link corrections; new understanding ⇒ new ADR that supersedes.
- Every material decision affecting behavior, format, security, compatibility, or scope gets an ADR.

## Template

Use [ADR-0001-template.md](ADR-0001-template.md) as the starting point (it doubles as the canonical template until ADR-0001 is created; when the first real ADR is written, it becomes `ADR-0001-*.md` and the template moves to `../templates/ADR_TEMPLATE.md`).

## Index

| ID | Title | Status | Date |
|---|---|---|---|
| [ADR-0001](ADR-0001-gate-scope.md) | Benchmark gate scope | **Accepted** (delegated) | 2026-10-15 |
| [ADR-0002](ADR-0002-brotli-role.md) | Brotli role | **Accepted** (delegated) | 2026-10-15 |
| [ADR-0003](ADR-0003-ppmd-role.md) | PPMd role | **Accepted** (delegated) | 2026-10-15 |
| [ADR-0004](ADR-0004-cleaning-error-metric.md) | Cleaning error metric | **Accepted** (delegated) | 2026-10-15 |
| [ADR-0005](ADR-0005-python-version.md) | Python version range | **Accepted** (delegated) | 2026-10-15 |
| [ADR-0006](ADR-0006-license-mit.md) | License = MIT | **Superseded** by ADR-0009 | 2026-10-15 |
| [ADR-0007](ADR-0007-container-v0-freeze.md) | `.lxz` v0 layout freeze | **Accepted** w/ recorded amendments (delegated) | 2026-10-16 |
| [ADR-0008](ADR-0008-gui-toolkit-architecture.md) | GUI toolkit, packaging & architecture | **Accepted** (delegated) | 2026-10-17 |
| [ADR-0009](ADR-0009-license-polyform-noncommercial.md) | License = PolyForm Noncommercial 1.0.0 (supersedes ADR-0006) | **Accepted** (owner decision) | 2026-10-29 |
| [ADR-0010](ADR-0010-lxdb-direction.md) | `.lxdb` direction — container-of-containers vs block pool (no byte layout) | **Accepted** (owner delegation) | 2026-10-29 |
| [ADR-0011](ADR-0011-gui-process-separation.md) | GUI distribution — process separation, not in-process linking | **Accepted** (owner choice) | 2026-10-29 |
| [ADR-0012](ADR-0012-default-encode-level.md) | Default zstd level = 9 (one source of truth across library, CLI, GUI) | **Accepted** (owner delegation) | 2026-10-29 |
| [ADR-0014](ADR-0014-ziptastic-codec.md) | Second codec — ziptastic (CHCE) behind a codec registry | **Accepted** (owner delegation) | 2026-11-07 |
| [ADR-0015](ADR-0015-codec-policy.md) | Codec policy — zstd stays the default, CHCE is the documented max-ratio preset (closes OQ-16) | **Accepted** (owner decision) | 2026-11-07 |
| [ADR-0016](ADR-0016-queryable-archive.md) | Queryable compressed archive — SQLite index over `.lxz` payloads (no new format bytes; `.lxdb` still gated) | **Accepted** (owner decision) | 2026-11-07 |
| [ADR-0017](ADR-0017-pdf-engine.md) | PDF ingestion engine — pypdf (BSD-3) over PyMuPDF (AGPL); closes ADR-0009's open PyMuPDF item | **Accepted** (owner delegation) | 2026-11-07 |
| [ADR-0018](ADR-0018-level-usage-error.md) | An out-of-range `--level` is a usage error (exit 2) on every surface — makes the GUI↔CLI parity claim true | **Accepted** (owner delegation) | 2026-11-07 |
| [ADR-0019](ADR-0019-ocr-plugin.md) | OCR as an external plugin — Tesseract as a binary, no PDF renderer (embedded page images via pypdf + Pillow) | **Accepted** (owner delegation) | 2026-11-07 |
| [ADR-0020](ADR-0020-codec-id-naming.md) | `codec_id` names a level it does not use — rename to a level-neutral id at v0→v1, old id read as an alias | **Proposed** (awaiting owner decision) | 2026-11-08 |
| [ADR-0021](ADR-0021-codec-policy-v2.md) | Codec policy v2 — **PPMd is the max-ratio preset** (ties CHCE at 7× the speed, no external binary); CHCE demoted to the extreme option; zstd stays default | **Withdrawn** same day — PPMd corrupts 3–8 % of real files; CHCE stays the preset | 2026-11-08 |
| [ADR-0022](ADR-0022-language-plugins.md) | **Language support arrives as plugins** (cleaning rules + tokenizer + optional dictionary/OCR hints); English becomes the first plugin; decoding never needs one | **Accepted** (owner direction) | 2026-11-08 |
| [ADR-0023](ADR-0023-plugin-provenance.md) | **A plugin's provenance is recorded in the header** (`pack(canonicalizer_version=...)`, default unchanged byte for byte); **Hindi ships as a separate distribution** (`packages/lexora-lang-hi`, HI-R01 = NFC); readable without the plugin | **Accepted** | 2026-11-09 |
| [ADR-0013](ADR-0013-lxdb-layout.md) | `.lxdb` single-file shape + mutation model (append payload, rewrite index, commit by superblock flip) — **no byte layout** | **Proposed** (blocked on G2) | 2026-11-07 |

Template location note: the canonical template now lives at [../templates/ADR_TEMPLATE.md](../templates/ADR_TEMPLATE.md); `ADR-0001-template.md` remains for historical continuity only.
| [ADR-0026](ADR-0026-cost-based-selection.md) | **Cost-based selection is a whole-archive trial behind a flag** — the container carries one `codec_id` (ADR-0007 frozen), so per-block argmin is a v1 format; the measured trade on the shipped codec is 6.59 % smaller for 6.0× the time, and the CHCE candidate could not be measured | **Proposed** | 2026-11-23 |
| [ADR-0025](ADR-0025-gram-index-layout.md) | **The gram index keeps its layout** — the cost is row count, not gram width: hashing buys 10–16 %, an inverted index 2.32× only where documents share bigrams and 13 % larger on one document, so nothing migrates and the "5×" becomes the measured 3.32×–13.72× | **Accepted** | 2026-11-23 |
| [ADR-0024](ADR-0024-tokenizer-recording.md) | **The tokenizer is recorded per document, and CJK gets its own index** (`documents.tokenizer`, `documents_fts_trigram` at `detail=full`, schema v2 migrated in place); `zh-1` is the third language and the first to declare a tokenizer other than `unicode61` | **Accepted** | 2026-11-18 |
| [ADR-0029](ADR-0029-gram-coverage-recorded-or-derived.md) | **The gram index RECORDS the documents it does not hold** instead of re-deriving them by walking the corpus on every short query — the walk grows ×16.5 over a ×21.67 corpus (990 steps at 65 live documents) and the recorded read is 16 at every size, for 54 steps (3.3 %) on each document write; the derived walk is kept as the test's oracle, because a wrongly absent row is a silent wrong answer | **Accepted** — schema v4 is the next increment | 2026-12-20 |
| [ADR-0030](ADR-0030-document-row-carries-blob-bytes.md) | **The document row carries its blob's two byte numbers** (`canonical_bytes`, `stored_bytes`) so `stats()` no longer LEFT JOINs `blobs` once per row — the join was 788 of the pass's 1,862 VM steps at 65 documents; the pass is 1,470 and the whole report 1,925 → 1,533, for 4 VM steps on `add()`; the joined statement is the test's oracle | **Accepted** — schema v5 landed | 2026-12-28 |

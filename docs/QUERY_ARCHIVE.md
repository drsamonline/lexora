# The queryable archive — how to use it

`lexora db` turns a tree of documents into a **compressed archive you can query**: SQL
over metadata fields, full-text search inside the documents, and retrieval of only what
you asked for. Design and its trade-offs: [ADR-0016](ADR/ADR-0016-queryable-archive.md).

A catalog is a directory holding `catalog.sqlite` (the index) and `blobs/` (the documents,
as ordinary `.lxz` archives). Nothing new is invented in the storage format — see
[ADR-0016](ADR/ADR-0016-queryable-archive.md) for why that matters.

## Quick start

```bash
lexora db init  --root myarchive
lexora db add   --root myarchive --in book.txt --path "books/book.txt" \
                --title "Moby Dick" --meta lang=en --meta year=1851
lexora db search --root myarchive --query whale
lexora db search --root myarchive --filter lang=en --filter year=1851
lexora db get    --root myarchive "books/book.txt" --out moby.txt
lexora db stats  --root myarchive
```

`add` **ingests, then canonicalises** (CAN-R01/R02/R05). A `.txt` contributes its own
bytes; a **`.pdf` contributes its text layer** and needs the optional extra:

```bash
pip install 'lexora[pdf]'
lexora db add --root myarchive --in paper.pdf --path "papers/paper.pdf" \
              --meta collection=biology
```

Provenance is stored with every document — `mode` (`text` / `pdf-text-layer`), `engine`,
`engine_version`, `pages`, `pages_without_text`, `text_sha256` — so you can filter on it:

```bash
lexora db search --root myarchive --filter mode=pdf-text-layer
```

A **scanned PDF** (no text layer) is refused with a message naming `--ocr`, and nothing is
archived. With the OCR plugin installed and `--ocr`, the pages are OCR'd instead:

```bash
pip install 'lexora[ocr]'          # pypdf + Pillow
# plus the system binary: apt install tesseract-ocr  (or brew install tesseract)
lexora db add --root myarchive --in scan.pdf --path "scans/scan.pdf" --ocr --lang eng
```

OCR runs the **external `tesseract` binary** (`$LEXORA_TESSERACT`, else `PATH`) — it is not
vendored, exactly like the ziptastic codec. No PDF renderer is involved: the embedded page
image is pulled out of the PDF directly, which keeps the scanner's own resolution. Provenance
records `mode: "ocr"`, the engine and its version, the languages, `pages_ocrd` and
`pages_failed`, so OCR'd text is never mistaken for a real text layer.

`--lang` takes Tesseract's own codes and accepts combinations: `--lang eng+chi_sim` for a
mixed-script document. A language whose `traineddata` is not installed will fail loudly — run
`tesseract --list-langs` to see what is actually available before choosing.

**Mixed-script documents need every script named.** A page of English with a table whose column
headers are Chinese will produce noise in those cells under `--lang eng` alone; there is no
auto-detection. Recorded because a real 99-page scan needed exactly that, and the failure is
silent — the OCR succeeds and the table is garbage.

**What OCR will get wrong, in order of how often it bites:** tables (linearised, columns
interleaved), anything handwritten or underlined (stray marks become characters), and repeated
boilerplate (a release stamp on every page becomes 99 copies of the same line — that is a
canonicalisation problem, not an OCR one). A mixed PDF keeps the pages that had text and reports the rest in
`pages_without_text`. Use `--no-canon` for text files to store bytes as given (a PDF
always contributes its text layer).

## What it costs

Measured on 19 Project Gutenberg books (19.4 MB canonical):

| | |
|---|---|
| payload | 6.5 MB (ratio **0.335** at the zstd-9 default; ≈0.24 with `--codec ziptastic`) |
| index | 1.48 MB — **7.6 % of the text**, 22.7 % of the compressed payload |
| query (index only) | **0.34 s** |
| retrieve one document (decode + verify) | **0.47 s** |

The index is the price of queryability, and it is stored uncompressed on purpose: you
cannot search a compressed index without decompressing it, which defeats the point.
`db stats` reports it rather than hiding it.

**It is a formula, not a percentage: `index ≈ 56 KiB fixed + ~7.5 % of text`.** Measured:
an empty catalog is 57,344 bytes; the 19-book catalog is 1.44 MB against 19.3 MB of text
(7.5 %); a *single* 40 KB document shows 185 %, because the fixed cost dominates it. So a
small archive pays for the index regardless of how little is in it, and only past a few MB
does the 7.5 % figure describe what you are paying.

## Searching

`--query` takes FTS5 syntax. **Phrase and NEAR search are not available** — the index is
built with `detail=column`, so `"captain ahab"` behaves as `captain AND ahab`. That is a
deliberate trade: positions would cost roughly 32 % of the text in index size.

Queries a user can actually type are handled: `self-attention` is retried as
`self AND attention` (FTS5 reads the hyphen as a syntax error), and `C++`, `AND` or an
unbalanced quote return no matches instead of a traceback.

`--filter key=value` matches a metadata field exactly (repeatable, ANDed with `--query`).
Metadata is stored as JSON per document, so any field you pass to `--meta` is filterable.

## Changing the archive

| Need | Command | What happens |
|---|---|---|
| add a document | `db add` | new blob + new row |
| edit a document | `db add` again with the same `--path` | **new version**; the old row is marked superseded and drops out of every query immediately |
| remove a document | `db delete --root DIR PATH` | tombstone; it disappears from `get` and `search`, bytes still on disk. Its index rows go with it, and that walk is bounded by the document, not by the archive |
| reclaim space | `db compact --root DIR` | removes superseded/deleted rows and orphaned blobs, then **rebuilds the index only if the index is stale** |
| check before reclaiming | `db compact --dry-run` | reports what *would* be removed, changes nothing |

`compact` is the only operation that destroys bytes, so it reports exactly what it
removed (`documents_removed`, `blobs_removed`, `bytes_freed`). The index rebuild is
**conditional**: `add` and `delete` already unindex every superseded version and every
tombstone, so a healthy compaction has nothing to repair, and rebuilding anyway re-decodes
every live blob to prove it. `compact` therefore counts stale postings — FTS rows whose
document is no longer live, which only the blob-already-gone path leaves behind — and
rebuilds when that count is non-zero. The report says which happened (`stale_postings`,
`index_rebuilt`, `blobs_verified`), so a compaction that verified nothing can never be read
as one that verified everything. Pass `--verify` to rebuild and re-verify every live blob
anyway: that is the store-integrity check, and it is the only call that catches a corrupt
live blob.

## Guarantees

- **Every returned byte is verified.** `get` decodes the `.lxz` and checks the result
  against the blob's SHA-256 before printing it. A damaged blob is refused, not served.
- **No stale reads.** Superseded and deleted documents never appear in `search` or `get`,
  even before `compact` runs.
- **Deduplication.** Identical content is stored once, whatever path it arrives under.
- **Crash safety.** The index is SQLite in WAL mode; a process killed mid-write rolls
  back to the last committed transaction. Blobs are written to a temp file and renamed.

## Known limits

- **One `.lxz` per document**, so each pays 168 bytes of container overhead plus 56 bytes
  per block. For a catalog of thousands of tiny documents that overhead dominates — the
  fix is `.lxdb` (ADR-0010/ADR-0013), not a tuning knob.
- **Compaction is O(archive)**: it decodes every live document to rebuild the index.
  Schedule it, do not run it casually.
- **`doc_grams` carries one index of its own.** The table is keyed gram-first, so a delete
  filtered on `doc_id` cannot use that key; `doc_grams_by_doc` is what keeps a delete — and
  therefore every re-`add` of an existing path — proportional to the document rather than to
  the archive (ADR-0028). It costs one index entry per gram row, which is the price of not
  walking the table on every edit.
- **Not a transactional database.** No concurrent writers, no row-level locking, no
  isolation levels. Single process, one writer, many readers.
- **Write speed follows the codec.** With `--codec ziptastic` (≈0.5 MB/s) this is an
  ingest-overnight archive, not an interactive one.

## GUI

**The query view ships.** Launch `lexora-gui` and press **Query archive…** in the ribbon, or
open it directly:

```python
from lexora.gui.query import build_panel
panel = build_panel("/path/to/archive")
```

It is a client of these commands, per [ADR-0011](ADR/ADR-0011-gui-process-separation.md):
the search box, filter box, result table and preview all shell out to `lexora db --json`,
so the GUI and the CLI cannot drift into two implementations — a parity test asserts they
return the same rows. The preview decodes **only** the selected document.

Still open: ingest and compact actions from the GUI, and moving `gui/service.py` onto
subprocess calls (the rest of ADR-0011).

# Next Session Resume Card

**Last verified state:** 2026-11-30 — `main` @ `b6b2b51`. **Gate: 889 passed, 2 skipped**, measured
on this machine with all three language plugins installed and `$LEXORA_ZIPTASTIC` pointed at the
fleet's binary; the two skips are the PySide6 GUI tests. `scripts/linkcheck.py` → ALL INTERNAL LINKS
OK. **No open PRs, no open issues.**

**Read this first, then [PATH_TO_V1.md](PATH_TO_V1.md) for the order and the scope, and
[P0_RUNBOOK.md](P0_RUNBOOK.md) for the one item that unblocks three others.** This card is the state
and the split of work.

## What changed since the last card (2026-11-23)

Eighteen PRs on 2026-11-23, all merged, and the shape of the remaining work changed with them:

- **The documents were reconciled with the code.** Six state documents, the requirements register
  (35 rows, all "Not started", rewritten to Met/Partial/Open with evidence), the landing page, and
  three benchmark ratios that turned out to be three different runs wearing one label — one of them
  with **no surviving artifact**, now marked withdrawn rather than quietly replaced.
- **Eleven guards** now fail a build when that class of drift returns: cited paths must exist, the
  state documents must agree on their last-verified date, published ratios are recomputed from the
  artifacts and keyed by `(system, revision)`, two ADRs are held to their artifact files, licence
  texts are SHA-256 pinned, an offline test removes the socket constructor, and the landing page may
  not deny a release the CHANGELOG names.
- **Five requirements closed with instruments, not sentences:** the cleaning-error audit (P3.5), the
  gram index measured instead of packed (ADR-0025 — the proposal was wrong), the cost auditor
  (REQ-CMP-004), dictionary lineage + offline (REQ-EXP-002/003), and Gujarati (REQ-CAN-005).
- **P0 became executable:** `P0_RUNBOOK.md` and `scripts/p0_preflight.py` — it was a list of
  conditions with no commands.
- **The fleet's binaries were found.** `xz`, `7z`, `brotli` and `ziptastic` were recorded as "absent
  from the environment" for weeks; `drsamonline/heavenzip` → `bin/` had them all along. Measured with
  them, the selector's trade is **23.49 % smaller for ~24× the time** (not 6.59 %), and PPMd is
  **0.54 % larger** than CHCE — which weakens OQ-18's premise.
- **The fleet's presentation standard** was applied (badges + support block); `shots` stays open
  because it needs a Qt machine.
- A later commit (2026-11-30, another session) added **"Where it sits in the fleet"** to the README,
  pointing at `compfactory/docs/FLEET.md` for the format boundaries. Do not duplicate that page.

## Where the project is

| | |
|---|---|
| Release | `v0.2.0-alpha.1` and `v0.1.0-alpha.1` — alpha, **not for production data**; **R5/P0 is still the one unmet release precondition** |
| Tests | 889 passed, 2 skipped (plugins + ziptastic installed); 862/15 in a bare pod |
| CLI | 11 subcommands; `zstd` default, `ziptastic` (CHCE) max-ratio preset, `ppmd` withdrawn |
| Archive | `.lxz` v0 frozen (ADR-0007); `codec_id` level-neutral (ADR-0020) |
| Query | `lexora db` — SQLite sidecar, schema **v4 on `main`** since 2026-12-22: `doc_grams` answers 1–2 char CJK queries and `doc_gram_gap` RECORDS the live trigram documents it does not hold, so the short-query read is a seek (16 VM steps at any size) instead of a walk of the corpus (990 steps at 65 documents) — [ADR-0029](ADR/ADR-0029-gram-coverage-recorded-or-derived.md). ADR-0025 measured the v3 shape at 3.32×–13.72× the payload. **The posting-list shape (PR #68, ADR-0027) is v5 if it lands** — v4 is taken: one delta-coded posting list per gram, **4.55× smaller** at 50 documents — see §In flight |
| Ingest | TXT + PDF text layer (ADR-0017); OCR via external Tesseract (ADR-0019); accuracy never checked against a human transcript |
| GUI | Query view, a client of the CLI (ADR-0011); no screenshots committed (needs Qt) |
| Languages | en, hi (`hi-1`), zh (`zh-1`, trigram), gu (`gu-1`) — all selectable with `--language` |
| Requirements | **4 open of 35**, each naming its evidence; the rest are Met or Partial-with-the-gap-stated |

## In flight — not from this session, and not merged

Two PRs opened on **2026-11-26 and 2026-11-28** carry the gram-index work past ADR-0025. They were
open when this card was written and must not be forgotten or duplicated:

| PR | What | State |
|---|---|---|
| **#68** | **posting lists (v5, not v4 — ADR-0029 took that number on 2026-12-22)** — one row per gram holding its document ids as delta-coded LEB128 varints, plus `doc_gram_docs` so "is this document indexed" stays a key lookup. ADR-0027 travels in that branch. **This is the encoding ADR-0025 did not measure**: every layout in that table stored ids at a fixed four bytes, and the deltas change the answer — v4 is **4.55× smaller** at 50 documents × 4,000 chars, and 5 % *larger* on a single document, which is the same regime ADR-0025 found | CI green; `mergeable: UNKNOWN` — needs a rebase before it can be read as ready |
| **#69** | **a delete follows a per-document gram digest**, not the vocabulary. Unindexing decoded every posting list (19,478 decodes, 1.08 s per delete on the 500-document shape); `doc_gram_digest` holds each document's sorted, front-coded gram set instead. ADR-0028 travels in that branch | stacked on #68; CI green, `mergeable: CLEAN` |

**What this means for ADR-0025:** it said "revisit the inverted index when P0 gives a real corpus".
It is being revisited already, with a better measurement than the ADR had — and the ADR's conclusion
(the v3 layout stays) is not contradicted so much as superseded for multi-document catalogs. Read
#68's table before quoting 3.32×–13.72× as the current cost.

## What is left, in the order it matters

1. **P0 — gate G2.** Blocks the headline claim, `.lxdb` and REQ-BMK-003 at once.
   [P0_RUNBOOK.md](P0_RUNBOOK.md) has the commands; `scripts/p0_preflight.py` checks the five things
   that otherwise fail at hour five. **Owner.**
2. **ADR-0026** — cost-based selection, **Proposed** and measured. Cannot be implemented until it is
   accepted or rejected. **Owner**, five minutes.
3. **REQ-CAN-007** — the cleaning-error rate. Instrument built and tested; needs **two reviewers**
   on the worksheet ([CLEANING_AUDIT.md](CLEANING_AUDIT.md) §5, P7.9).
4. **REQ-RES-001** — a second machine class (REF-4G). Arrives free with P0 if run elsewhere.
5. **REQ-CAN-006** — confidence-gated correction; the feature does not exist, so nothing gates it.
6. **Screenshots** — `docs/assets/app-desktop.png` at 1280×1600 needs `pip install 'lexora[gui]'`
   on a machine with libEGL, then `python3 scripts/gen_screenshots.py`. `app-mobile.png` is a
   desktop app's non-existent mobile UI and stays undone rather than faked.

## Who does what

**Nothing on the list above can be finished by a session alone.** That is the honest state, and it is
what the guards were for: the repository now holds itself still while the decisions wait.

| A session can | Only the owner can |
|---|---|
| read the register, re-measure, and fix a drift the guards did not cover | **run P0** (P7.1) and **sign the revision off** (P7.2) |
| extend a guard when a new claim appears | **accept or reject ADR-0026** (P7.3-adjacent) |
| build `--select` *after* ADR-0026 is accepted | **review the cleaning sample** (P7.9) |
| run the fleet audit and fix what it reports | **OQ-18** — what replaces PPMd, with the 0.54 % measurement in hand (P7.3) |
| draft the next ADR | **OCR language scope** (P7.4), **commercial licence** (P7.5), **PyPI** (P7.6) |
| | **review doc Batches D–E** (P7.7), **rotate the old chat token** (P7.8) |

## The method, when a document looks wrong

`drsamonline/skills` → **`doc-claims-guard`** (written from this project's session on 2026-11-23):
list every checkable claim, give each a source of truth or withdraw it, recompute before rewriting,
then add a guard and **mutation-test it** — reintroduce the defect and watch the guard go red. A
guard that has never been seen to fail is a comment.

The two guards worth copying into any repo are in that skill's `scripts/`: cited paths must exist,
and a fact read from its source file must agree with the prose that quotes it.

## Standing rules that are easy to lose

- **Verify before claiming.** Five sessions running have found a check that lied — including one that
  invented a 20.4 % error rate from a diff-alignment artefact. Run the command, read the output,
  prefer the check where you *see* the failure.
- **A number in prose is a claim.** The live count is the CI badge; a measured count lives in
  [STATUS.md](STATUS.md) next to its date. `tests/test_readme_claims.py` enforces the shape.
- **A figure with no artifact is withdrawn, not replaced.** Two were in that state; both are now
  marked as withdrawn with the reason.
- **"Absent from the environment" is not "absent from the estate."** Check `heavenzip` → `bin/`
  before recording a tool as unavailable.
- **`--level` is a usage error (exit 2) when out of range** on every verb (ADR-0018).
- **PPMd is a baseline, not a codec** (ADR-0021 withdrawn). A test asserts it stays unregistered.
- **Plugins affect ingestion only; decoding never needs one** (ADR-0022).
- **No format bytes before the gate** — `.lxdb` waits for G2, exactly as `.lxz` waited for ADR-0007.

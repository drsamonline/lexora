# Contributing to LEXORA

> **Project status: design & documentation phase.** No implementation code exists yet. This guide reflects how the project is actually run today (documentation batches with strict honesty rules) and what will change when code lands.
> **Last verified:** 2026-11-23 against `main` @ `931aac4`.

## What this project is (and is not)

LEXORA is a text-cleaning and exact-compression system being built through a staged documentation foundation (Batches A–E) before any code. Read [README.md](README.md) and [docs/STATUS.md](docs/STATUS.md) first — they state honestly what is real versus planned.

The authoritative design source is [LEXORA_Full_Blueprint_Design_Master_Prompt.md](LEXORA_Full_Blueprint_Design_Master_Prompt.md).

## Ground rules (non-negotiable)

1. **Honesty over polish.** Never claim a feature, test, benchmark, build, audit, or commit succeeded unless it actually ran and was verified. Never fabricate numbers, contacts, SLAs, CI runs, or badges.
2. **No placeholder files.** Do not create empty or stub documents/files "for later." If something doesn't exist yet, link-checkable prose says so (see the status legend in [docs/index.md](docs/index.md)).
3. **Don't claim improvement before measurement.** Compression-gain statements are prohibited until a reproducible held-out benchmark under the frozen protocol ([docs/BENCHMARK_PROTOCOL.md](docs/BENCHMARK_PROTOCOL.md)) demonstrates them. [docs/BENCHMARK_RESULTS.md](docs/BENCHMARK_RESULTS.md) must stay empty of numbers until then.
4. **Never commit credentials.** Tokens, keys, and passwords do not go into commits, remote URLs, or docs. If a token appears in output by accident, scrub it and record the correction in [docs/SESSION_LOG.md](docs/SESSION_LOG.md).
5. **Security ≠ implemented.** Nothing is hardened yet; see [SECURITY.md](SECURITY.md) for reporting and [docs/SECURITY_ARCHITECTURE.md](docs/SECURITY_ARCHITECTURE.md) for design intent only.

## Development workflow (current reality)

Work proceeds in dated sessions on documentation batches, tracked in [docs/PROGRESS.md](docs/PROGRESS.md):

1. Start by reading [docs/NEXT_SESSION.md](docs/NEXT_SESSION.md), [docs/STATUS.md](docs/STATUS.md), and the latest entry of [docs/SESSION_LOG.md](docs/SESSION_LOG.md).
2. Verify repo state first: `git status --short && git log --oneline -3 && git remote -v`.
3. Make changes per the conventions in [docs/DEVELOPMENT_SETUP.md](docs/DEVELOPMENT_SETUP.md) (including commit-message style currently in use: `docs: <scope> — <summary>`; formal Conventional Commits adoption is pending decision OQ-9 in [docs/DECISIONS.md](docs/DECISIONS.md)).
4. Run the one existing check before committing:

   ```bash
   python3 scripts/linkcheck.py   # must print: ALL INTERNAL LINKS OK (exit 0)
   ```

5. Update continuity files at session end: SESSION_LOG (append-only), STATUS, PROGRESS, NEXT_SESSION, CHANGELOG (Unreleased), and docs/index.md if links changed.
6. Commit. Pushes to the hosted repository require owner-supplied credentials; record push outcomes truthfully (including failures).

**There is a test suite and there is CI. There is still no linter.**

This paragraph said "There is no test suite, linter, or CI configured yet" until 2026-12-11.
Two thirds of that had been false for weeks:

| Claim | Reality (checked 2026-12-11) |
|---|---|
| "no test suite" | 52 test modules under `tests/`; `python3 -m pytest -q` reports **716 passed, 13 skipped** (README §Build & test, ~3m 38s, includes the fuzz and interruption suites) |
| "no CI configured" | `.github/workflows/ci.yml` runs on every push to `main` and on pull requests; it was green on `main` on 2026-11-13 and 2026-11-15 |
| "no linter" | **still true** — no ruff, flake8, black, isort or mypy configuration exists in `pyproject.toml` or as a config file |

What the suite covers, so nobody re-derives it: byte-exact golden vectors
(`tests/test_canon_vectors.py`, v001–v009), the canonicalisation invariants
(`tests/test_canonicalize_invariants.py` — idempotence, untouched alphabet, ASCII passthrough,
script-safety fuzz, output shape), codec round-trips on real text, the benchmark-claim checker,
the cleaning audit, CLI and GUI surfaces, and the corpus tooling.

What it does **not** cover: generative property testing. The invariant tests use `random` with
fixed seeds and hand-written cases, so a failure is reproducible but never shrunk to a minimal
input. Hypothesis strategies would add shrinking; nothing else here needs it.

The honesty rule above still applies, and it is why this correction matters: a contributor who
read this paragraph would not have run the suite, and a maintainer who trusted it might have
added a second CI file.

## Branching and pull requests

- `main` holds the latest reviewed state that has been merged locally/pushed by the owner.
- Session work happens on topic branches (e.g. batch branches) and reaches `main` via fast-forward merges or PRs reviewed by the owner.
- Use the PR template at [.github/pull_request_template.md](.github/pull_request_template.md); answer every section honestly — "not run" is an acceptable and expected answer for checks that don't exist yet.
- Issues: use the templates in [.github/ISSUE_TEMPLATE/](.github/ISSUE_TEMPLATE/). Search existing issues first.

## Contribution ideas that are useful right now

- Owner review feedback on drafted documents (Batch D especially — see docs/STATUS.md blockers).
- Answers or delegations for open questions OQ-5…OQ-10 in [docs/DECISIONS.md](docs/DECISIONS.md).
- Documentation errors: point out any statement that contradicts verified reality; corrections are appended to SESSION_LOG, never rewritten into history.

That paragraph used to say this file would gain environment setup and test commands "when Phase 1
code begins". Phase 1 began, shipped two alphas, and the sentence stayed. So: the setup and the
gate are real, and they live where they are maintained rather than copied here —
[README.md](README.md) §Installation / Quick start for the editable install and the extras,
[docs/DEVELOPMENT_SETUP.md](docs/DEVELOPMENT_SETUP.md) for a working environment,
[docs/TEST_STRATEGY.md](docs/TEST_STRATEGY.md) for what the suites are for, and
[docs/PATH_TO_V1.md](docs/PATH_TO_V1.md) §5 for the two gate commands
(`python3 -m pytest -q` and `python3 scripts/linkcheck.py`). A number written into this file would
be a claim nothing recomputes, which is the failure mode the project has already been bitten by
four times.

## Code of conduct / scope reminders

- Similarity alone must never trigger automatic deletion of text. Compression is not encryption. See non-goals in [docs/PROJECT_CHARTER.md](docs/PROJECT_CHARTER.md).
- Privacy rules for corpus/dictionary data: [docs/PRIVACY_AND_DATA_HANDLING.md](docs/PRIVACY_AND_DATA_HANDLING.md).

Questions? Open an issue — there is no other contact channel, and inventing one would violate rule #1.

## Licensing of contributions

LEXORA is licensed **PolyForm Noncommercial 1.0.0** ([LICENSE](LICENSE), [ADR-0009](docs/ADR/ADR-0009-license-polyform-noncommercial.md)) — source-available, **not** OSI-approved open source; commercial use needs a separate licence.

By submitting a patch, issue or pull request you agree that:

1. you have the right to submit it, and it is your own work or properly attributed;
2. it is licensed to this project under the **same terms** as the project (PolyForm Noncommercial 1.0.0), so the project can ship it under one licence without a compatibility puzzle;
3. you are **not** granting the project permission to relicense your contribution commercially on your behalf — that needs a separate agreement.

If you cannot agree to (2), please open an issue describing the change instead of sending a patch. This section exists because the project deliberately uses a non-OSI licence: an inbound contribution under an incompatible licence would make the outbound licence hard to enforce, which is worse than a missing feature.

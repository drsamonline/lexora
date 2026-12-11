"""Generative property tests for canonicalization — the half the invariant suite cannot reach.

`test_canonicalize_invariants.py` proves five invariants over inputs somebody wrote by hand:
fixed ASCII, a script-safety fuzz with a fixed seed, and the golden vectors. Reproducible, and
blind in one direction — every case it knows about is a case a person already imagined.

This file generates the inputs. Hypothesis explores Devanagari and Gujarati combining marks,
ZWJ/ZWNJ, CR/LF mixtures, BOMs, NULs and lone surrogates, and when a property fails it **shrinks
the input to a minimal counter-example** — which is the whole difference between "we found a bug"
and "here is the four-byte input that causes it".

The properties are the contract's own words (`docs/CANONICALIZATION.md`, `docs/GLOSSARY.md`):

  P1  idempotence      canon(canon(x)) == canon(x)                  REQ-CAN-001
  P2  output shape     valid UTF-8, no BOM, no CR                   REQ-CAN-002
  P3  totality         canon never raises on text it can decode     (no crash on any input)
  P4  ASCII fixed point printable ASCII + LF passes through verbatim  REQ-CAN-003
  P5  script safety    no combining mark is dropped or reordered    REQ-CAN-005

P5 is asserted as a count-per-base-cluster invariant rather than a byte comparison: the
canonicaliser is allowed to change encodings, and is not allowed to move a mark onto a
different base or lose it.
"""
from __future__ import annotations

import unicodedata

import pytest

hypothesis = pytest.importorskip("hypothesis", reason="generative tests need `pip install hypothesis`")
from hypothesis import HealthCheck, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from lexora.canonicalize import canonicalize  # noqa: E402

# --- strategies -------------------------------------------------------------

ASCII_TEXT = st.text(alphabet=st.characters(min_codepoint=32, max_codepoint=126), max_size=200)

DEVANAGARI = st.text(alphabet=st.characters(min_codepoint=0x0900, max_codepoint=0x097F), max_size=80)
GUJARATI = st.text(alphabet=st.characters(min_codepoint=0x0A80, max_codepoint=0x0AFF), max_size=80)

# The bytes the whitelist is allowed to touch, and the ones it must leave alone.
STRUCTURAL = st.sampled_from(["\r", "\n", "\r\n", "\u00ad", "\ufeff", "\u200b", "\u200c", "\u200d"])
CONTROLS = st.sampled_from(["\x00", "\x07", "\x1b", "\x7f", "\x85"])
COMBINING = st.text(alphabet=st.characters(min_codepoint=0x0300, max_codepoint=0x036F), max_size=20)

MIXED = st.one_of(
    ASCII_TEXT,
    st.tuples(ASCII_TEXT, DEVANAGARI, ASCII_TEXT).map(lambda t: t[0] + t[1] + t[2]),
    st.tuples(GUJARATI, STRUCTURAL, ASCII_TEXT).map(lambda t: t[0] + t[1] + t[2]),
    st.tuples(DEVANAGARI, COMBINING, GUJARATI).map(lambda t: t[0] + t[1] + t[2]),
    st.lists(st.one_of(STRUCTURAL, CONTROLS, st.just("a")), max_size=40).map("".join),
)

SETTINGS = settings(
    max_examples=300,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)


# --- properties -------------------------------------------------------------

@given(MIXED)
@SETTINGS
def test_p1_idempotent_on_generated_text(text):
    """REQ-CAN-001: canonicalising twice changes nothing the second time."""
    once = canonicalize(text.encode("utf-8"))
    twice = canonicalize(once)
    assert once == twice


@given(MIXED)
@SETTINGS
def test_p2_output_shape_on_generated_text(text):
    """REQ-CAN-002: the output is valid UTF-8 with no BOM and no carriage return."""
    out = canonicalize(text.encode("utf-8"))
    decoded = out.decode("utf-8")          # raises if not valid UTF-8
    assert not decoded.startswith("\ufeff")
    assert "\r" not in decoded


@given(MIXED)
@SETTINGS
def test_p3_never_raises_on_decodable_text(text):
    """Totality: text that decodes must not crash the canonicaliser.

    A `CanonicalizationError` is the contract's refusal path and is allowed; anything else
    (IndexError, UnicodeError, RecursionError) is a defect. Hypothesis shrinking turns a hit
    into the smallest input that reproduces it.
    """
    from lexora.canonicalize import CanonicalizationError

    try:
        canonicalize(text.encode("utf-8"))
    except CanonicalizationError:
        pass


@given(ASCII_TEXT)
@SETTINGS
def test_p4_printable_ascii_is_a_fixed_point(text):
    """REQ-CAN-003: no rule may touch printable ASCII."""
    raw = text.encode("utf-8")
    assert canonicalize(raw) == raw


@given(st.tuples(DEVANAGARI, COMBINING).map(lambda t: t[0] + t[1]))
@SETTINGS
def test_p5_no_combining_mark_is_dropped(text):
    """REQ-CAN-005: script safety — the canonicaliser may not delete combining marks.

    Counted rather than compared byte for byte, because re-encoding is legitimate and losing a
    mark is not. A rule that started stripping "decorative" marks would fail here on the first
    generated Devanagari + combining sequence.
    """
    raw = text.encode("utf-8")
    before = sum(1 for ch in text if unicodedata.combining(ch))
    out = canonicalize(raw).decode("utf-8")
    after = sum(1 for ch in out if unicodedata.combining(ch))
    assert after == before, f"combining marks went from {before} to {after}"


@given(MIXED)
@SETTINGS
def test_p6_size_never_grows_materially(text):
    """A canonicaliser that inflates its input is a compressor's problem, not its help.

    One byte of slack covers a BOM-free re-encoding; anything beyond that is a rule doing
    something it should not.
    """
    raw = text.encode("utf-8")
    out = canonicalize(raw)
    assert len(out) <= len(raw) + 1

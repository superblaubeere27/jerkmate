"""
Tests for the Wiktionary-backed DB lookup layer.

These tests exercise the ``lookup()`` function in ``backend/db.py`` directly
against the real SQLite database.  The DB is read-only so tests are safe to
run any time.

Key scenarios tested:

* **Forms override** — spaCy fails to lemmatise an inflected form (lemma ==
  surface), but the forms table links the surface to the canonical headword.
  Example: ``съедим`` → ``съесть``.

* **POS tiebreaker** — when lemma == surface and both the headword and the
  forms-based entry have the same priority, the entry matching spaCy's POS
  wins.  Example: ``чай`` (NOUN) → ``чай`` (noun), not ``чаять`` (verb).

* **Forms-as-tiebreaker** — when lemma == surface and the lemma entry has
  the same POS (a stub/redirect), the forms-based canonical headword wins.
  Example: ``чай`` (VERB, unlikely in practice) → ``чаять`` (verb) beats
  the ``чай`` verb stub.

* **Normal lemmatisation** — when spaCy successfully changes the form, the
  lemma is authoritative and forms are supplemental.
  Example: ``хлеба`` → ``хлеб``, ``пили`` → ``пить``.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.db import lookup, open_db

_HERE = Path(__file__).resolve().parent
_DB = _HERE.parent / "data" / "russian_vocab.sqlite"


@pytest.fixture(scope="session")
def conn():
    """Open a read-only connection to the real DB for the whole session."""
    if not _DB.exists():
        pytest.skip(f"Database not found: {_DB}")
    return open_db(_DB)


# ── helpers ────────────────────────────────────────────────────────────────

def _word(entry):
    return entry.word if entry else None


def _pos(entry):
    return entry.pos if entry else None


def _alts(alts):
    return [(a.word, a.pos) for a in alts]


# ── forms override: spaCy fails to lemmatise ────────────────────────────────


class TestFormsOverride:
    """When spaCy returns the surface as its own lemma (lemma == surface),
    the forms table should redirect to the canonical headword."""

    def test_syedim_redirects_to_syest(self, conn):
        """съедим → съесть (verb, first-person plural future)"""
        entry, alts = lookup(conn, lemma="съедим", surface="съедим", upos="VERB")
        assert _word(entry) == "съесть"
        assert _pos(entry) == "verb"
        # The stub entry should appear in alternatives
        alt_words = {a.word for a in alts}
        assert "съедим" in alt_words


# ── POS tiebreaker ─────────────────────────────────────────────────────────


class TestPOSTiebreaker:
    """When both a headword and a forms-based entry tie on priority, the
    spaCy POS match should decide."""

    def test_chai_noun_wins_over_chayat(self, conn):
        """чай (NOUN) → чай (noun), not чаять (verb)"""
        entry, alts = lookup(conn, lemma="чай", surface="чай", upos="NOUN")
        assert _word(entry) == "чай"
        assert _pos(entry) == "noun"

    def test_chai_verb_uses_chayat(self, conn):
        """чай (VERB) → чаять (verb), via forms tiebreaker"""
        entry, alts = lookup(conn, lemma="чай", surface="чай", upos="VERB")
        assert _word(entry) == "чаять"
        assert _pos(entry) == "verb"


# ── normal lemmatisation ───────────────────────────────────────────────────


class TestNormalLemmatisation:
    """When spaCy successfully changes the form (lemma != surface), the
    lemma match is authoritative and forms are supplemental."""

    def test_khleba_lemmatised_to_khleb(self, conn):
        """хлеба → хлеб (genitive singular / nominative plural)"""
        entry, alts = lookup(conn, lemma="хлеб", surface="хлеба", upos="NOUN")
        assert _word(entry) == "хлеб"
        assert _pos(entry) == "noun"

    def test_pili_lemmatised_to_pit(self, conn):
        """пили → пить (past plural)"""
        entry, alts = lookup(conn, lemma="пить", surface="пили", upos="VERB")
        assert _word(entry) == "пить"
        assert _pos(entry) == "verb"

    def test_svarim_lemmatised_to_svarit(self, conn):
        """сварим → сварить (first-person plural future) — spaCy correctly
        lemmatises this one on its own."""
        entry, alts = lookup(conn, lemma="сварить", surface="сварим", upos="VERB")
        assert _word(entry) == "сварить"
        assert _pos(entry) == "verb"


# ── base form (no change) ──────────────────────────────────────────────────


class TestBaseForm:
    """Words already in their canonical form (lemma == surface) should
    resolve cleanly to the headword matching spaCy's POS."""

    def test_khleb_noun(self, conn):
        """хлеб (NOUN) → хлеб"""
        entry, alts = lookup(conn, lemma="хлеб", surface="хлеб", upos="NOUN")
        assert _word(entry) == "хлеб"
        assert _pos(entry) == "noun"

    def test_varjene_noun(self, conn):
        """варенье (NOUN) → варенье"""
        entry, alts = lookup(conn, lemma="варенье", surface="варенье", upos="NOUN")
        assert _word(entry) == "варенье"
        assert _pos(entry) == "noun"


# ── edge cases ─────────────────────────────────────────────────────────────


class TestEdgeCases:
    """Unknown words and punctuation should return nothing."""

    def test_unknown_word(self, conn):
        """A made-up word returns None"""
        entry, alts = lookup(conn, lemma="крякозябра", surface="крякозябра", upos="NOUN")
        assert entry is None
        assert alts == []

    def test_empty_string(self, conn):
        entry, alts = lookup(conn, lemma="", surface="", upos="")
        assert entry is None
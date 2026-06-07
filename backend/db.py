"""
SQLite lookup layer for russian_vocab.sqlite.

Lookup strategy for a given (lemma, surface_form, upos) triple:
  1. Exact match: entries.word = lemma
  2. Accent-stripped lemma
  3. Surface form as headword
  4. Reverse lookup via forms table (inflected surface → entry)

Candidates are deduplicated and sorted so POS-matching entries come first.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Optional

from .inflections import build_inflections
from .models import (
    Entry, Example, InflectedForm, InflectionTable, Inflections,
    Pronunciation, RelatedForm, Sense,
)

_ACCENT = "\u0301"

UPOS_TO_POS_GROUP: dict[str, str] = {
    "NOUN": "noun",
    "PROPN": "noun",
    "VERB": "verb",
    "AUX": "verb",
    "ADJ": "adjective",
    "ADV": "adverb",
    "PRON": "pronoun",
    "DET": "pronoun",
    "NUM": "numeral",
    "CCONJ": "conjunction",
    "SCONJ": "conjunction",
    "ADP": "preposition",
    "PART": "particle",
    "INTJ": "interjection",
}


def strip_accents(s: str) -> str:
    return s.replace(_ACCENT, "")


# Expression used to accent-strip a column in SQL (acute U+0301, grave U+0300).
_STRIP_EXPR = "replace(replace(lower({col}), char(769), ''), char(768), '')"


def ensure_indexes(path: Path) -> None:
    """
    Create performance indexes that the build script did not add.
    Opens a short-lived writable connection; safe to call at startup.
    All CREATE INDEX statements use IF NOT EXISTS so they are idempotent.
    Total one-time cost: ~5 s on a fresh DB.
    """
    strip_word  = _STRIP_EXPR.format(col='word')
    strip_form  = _STRIP_EXPR.format(col='form')
    with sqlite3.connect(str(path)) as conn:
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_entries_word_lower "
            "ON entries(lower(word))"
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_entries_word_plain "
            f"ON entries({strip_word})"
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_forms_form_plain "
            f"ON forms({strip_form})"
        )


def open_db(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA query_only=ON")
    return conn


def _load_pronunciations(conn: sqlite3.Connection, source_id: str) -> list[Pronunciation]:
    rows = conn.execute(
        """
        SELECT ipa, audio_ogg_url, audio_mp3_url
        FROM pronunciations
        WHERE entry_source_id = ?
        ORDER BY ordinal
        """,
        (source_id,),
    ).fetchall()
    return [
        Pronunciation(
            ipa=r["ipa"] or None,
            audio_ogg_url=r["audio_ogg_url"] or None,
            audio_mp3_url=r["audio_mp3_url"] or None,
        )
        for r in rows
    ]


def _load_senses(conn: sqlite3.Connection, source_id: str) -> list[Sense]:
    sense_rows = conn.execute(
        """
        SELECT sense_index, gloss_text, tags_json, categories_json, topics_json
        FROM senses
        WHERE entry_source_id = ?
        ORDER BY sense_index
        """,
        (source_id,),
    ).fetchall()

    ex_rows = conn.execute(
        """
        SELECT sense_index, text, roman, translation, english, literal_meaning, ref
        FROM examples
        WHERE entry_source_id = ?
        ORDER BY sense_index, example_index
        """,
        (source_id,),
    ).fetchall()

    examples_by_sense: dict[int, list[Example]] = {}
    for ex in ex_rows:
        si = ex["sense_index"]
        examples_by_sense.setdefault(si, []).append(
            Example(
                text=ex["text"] or None,
                roman=ex["roman"] or None,
                translation=ex["translation"] or None,
                english=ex["english"] or None,
                literal_meaning=ex["literal_meaning"] or None,
                ref=ex["ref"] or None,
            )
        )

    def _parse_strlist(j: Optional[str]) -> list[str]:
        """Parse a JSON list that may contain strings or {name, ...} dicts."""
        if not j:
            return []
        try:
            v = json.loads(j)
            if not isinstance(v, list):
                return []
            return [
                item["name"] if isinstance(item, dict) else str(item)
                for item in v
                if item  # skip nulls/empty
            ]
        except (json.JSONDecodeError, TypeError, KeyError):
            return []

    senses = []
    for r in sense_rows:
        si = r["sense_index"]
        senses.append(
            Sense(
                sense_index=si,
                gloss_text=r["gloss_text"] or None,
                tags=_parse_strlist(r["tags_json"]),
                categories=_parse_strlist(r["categories_json"]),
                topics=_parse_strlist(r["topics_json"]),
                examples=examples_by_sense.get(si, []),
            )
        )
    return senses


def _load_inflections(conn: sqlite3.Connection, source_id: str) -> tuple[Inflections, list[RelatedForm]]:
    form_rows = conn.execute(
        """
        SELECT form, roman, source, kind, tags_json, links_json
        FROM forms
        WHERE entry_source_id = ?
        ORDER BY form_index
        """,
        (source_id,),
    ).fetchall()

    raw = build_inflections([dict(r) for r in form_rows])

    def _make_table(d: Optional[dict]) -> Optional[InflectionTable]:
        if d is None:
            return None
        return InflectionTable(
            class_tags=d["class_tags"],
            rows=[InflectedForm(form=r["form"], tags=r["tags"]) for r in d["rows"]],
        )

    inflections = Inflections(
        declension=_make_table(raw["declension"]),
        conjugation=_make_table(raw["conjugation"]),
    )
    related = [RelatedForm(form=r["form"], tags=r["tags"]) for r in raw["related_forms"]]
    return inflections, related


def _hydrate(conn: sqlite3.Connection, entry_row: sqlite3.Row) -> Entry:
    sid = entry_row["source_id"]
    inflections, related = _load_inflections(conn, sid)
    return Entry(
        source_id=sid,
        word=entry_row["word"],
        pos=entry_row["pos"] or None,
        pos_group=entry_row["pos_group"] or None,
        pronunciations=_load_pronunciations(conn, sid),
        senses=_load_senses(conn, sid),
        inflections=inflections,
        related_forms=related,
    )


def lookup(
    conn: sqlite3.Connection,
    lemma: str,
    surface: str,
    upos: str,
) -> tuple[Optional[Entry], list[Entry]]:
    """
    Look up DB entries for a token.
    Returns (best_entry, alternatives).

    Priority tiers:
      0 = lemma match or forms-reverse (tied at same priority when lemma is
          the surface form; the forms-reverse entry wins ties via its link to
          the canonical headword)
      1 = forms-reverse when spaCy successfully lemmatised (supplemental)
      2 = supplement     (surface form used as headword — often a stub/redirect)
    """
    pos_group = UPOS_TO_POS_GROUP.get(upos)
    lemma_lower   = lemma.lower()
    lemma_plain   = strip_accents(lemma_lower)
    surface_lower = surface.lower()
    surface_plain = strip_accents(surface_lower)

    # Did spaCy actually change the form?
    spacy_lemmatised = (lemma_lower != surface_lower)
    # When spaCy changed the form, its lemma is authoritative; forms are supplementary.
    # When the word is already its own lemma (e.g. "чай", "дом"), both lemma and forms
    # can be valid — give them equal priority so the POS-based tiebreaker decides.
    LEMMA_PRI   = 0
    FORMS_PRI   = 1 if spacy_lemmatised else 0
    SURFACE_PRI = 2  # surface-as-headword (often a redirect stub) is always last

    # SQL helper: strip combining acute (U+0301) and grave (U+0300) from a column
    def _ws(col: str) -> str:
        return _STRIP_EXPR.format(col=col)

    seen_ids: set[str] = set()
    candidate_rows: list[tuple[int, bool, sqlite3.Row]] = []

    def _add_rows(rows: list[sqlite3.Row], priority: int, from_forms: bool = False) -> None:
        for r in rows:
            if r["source_id"] not in seen_ids:
                seen_ids.add(r["source_id"])
                candidate_rows.append((priority, from_forms, r))

    # 1. Exact lowercase lemma match.
    _add_rows(conn.execute(
        "SELECT * FROM entries WHERE lower(word) = ?", (lemma_lower,)
    ).fetchall(), LEMMA_PRI)

    # 2. Accent-stripped lemma — catches DB entries stored as e.g. "суме́ть".
    _add_rows(conn.execute(
        f"SELECT * FROM entries WHERE {_ws('word')} = ?", (lemma_plain,)
    ).fetchall(), LEMMA_PRI)

    # 3. Surface form as headword (only meaningful when spaCy changed the form).
    if spacy_lemmatised:
        if surface_lower not in (lemma_lower, lemma_plain):
            _add_rows(conn.execute(
                "SELECT * FROM entries WHERE lower(word) = ?", (surface_lower,)
            ).fetchall(), SURFACE_PRI)
        if surface_plain not in (lemma_lower, lemma_plain, surface_lower):
            _add_rows(conn.execute(
                f"SELECT * FROM entries WHERE {_ws('word')} = ?", (surface_plain,)
            ).fetchall(), SURFACE_PRI)

    # 4. Reverse forms lookup — always run so Wiktionary's inflection tables can
    #    override stub headword entries when spaCy's lemmatisation failed.
    #    Uses SQL accent-stripping so accented forms like "суме́ете" are matched.
    forms_terms = list(dict.fromkeys([surface_plain, lemma_plain]))  # deduped
    placeholders = ", ".join("?" * len(forms_terms))
    _add_rows(conn.execute(
        f"""
        SELECT DISTINCT e.*
        FROM entries e
        JOIN forms f ON f.entry_source_id = e.source_id
        WHERE {_ws('f.form')} IN ({placeholders})
          AND f.kind = 'inflected'
        """,
        forms_terms,
    ).fetchall(), FORMS_PRI, from_forms=True)

    if not candidate_rows:
        return None, []

    def _rank(item: tuple[int, bool, sqlite3.Row]) -> tuple[int, int, int, str]:
        src_priority, from_forms, r = item
        pg = r["pos_group"] or ""
        # When priority and POS match are tied, prefer the entry that was
        # found via the forms table — it links inflected surfaces to their
        # canonical headword, and beats a stub/redirect headword entry.
        return (src_priority, 0 if pg == pos_group else 1, 0 if from_forms else 1, r["word"])

    candidate_rows.sort(key=_rank)
    entries = [_hydrate(conn, r) for _, _, r in candidate_rows]
    return entries[0], entries[1:]

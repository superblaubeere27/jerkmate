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

    def _parse(j: Optional[str]) -> list:
        if not j:
            return []
        try:
            v = json.loads(j)
            return v if isinstance(v, list) else []
        except (json.JSONDecodeError, TypeError):
            return []

    senses = []
    for r in sense_rows:
        si = r["sense_index"]
        senses.append(
            Sense(
                sense_index=si,
                gloss_text=r["gloss_text"] or None,
                tags=_parse(r["tags_json"]),
                categories=_parse(r["categories_json"]),
                topics=_parse(r["topics_json"]),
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
    """
    pos_group = UPOS_TO_POS_GROUP.get(upos)
    lemma_plain = strip_accents(lemma)
    surface_plain = strip_accents(surface)

    seen_ids: set[str] = set()
    candidate_rows: list[sqlite3.Row] = []

    def _add_rows(rows: list[sqlite3.Row]) -> None:
        for r in rows:
            if r["source_id"] not in seen_ids:
                seen_ids.add(r["source_id"])
                candidate_rows.append(r)

    # 1. Exact lemma match.
    _add_rows(conn.execute(
        "SELECT * FROM entries WHERE word = ?", (lemma,)
    ).fetchall())

    # 2. Accent-stripped lemma.
    if lemma_plain != lemma:
        _add_rows(conn.execute(
            "SELECT * FROM entries WHERE word = ?", (lemma_plain,)
        ).fetchall())

    # 3. Surface form as headword.
    if surface not in (lemma, lemma_plain):
        _add_rows(conn.execute(
            "SELECT * FROM entries WHERE word = ?", (surface,)
        ).fetchall())
    if surface_plain not in (lemma, lemma_plain, surface):
        _add_rows(conn.execute(
            "SELECT * FROM entries WHERE word = ?", (surface_plain,)
        ).fetchall())

    # 4. Reverse lookup via forms table.
    if not candidate_rows:
        _add_rows(conn.execute(
            """
            SELECT DISTINCT e.*
            FROM entries e
            JOIN forms f ON f.entry_source_id = e.source_id
            WHERE f.form IN (?, ?)
              AND f.kind = 'inflected'
            """,
            (surface, surface_plain),
        ).fetchall())

    if not candidate_rows:
        return None, []

    def _rank(r: sqlite3.Row) -> tuple[int, str]:
        pg = r["pos_group"] or ""
        return (0 if pg == pos_group else 1, r["word"])

    candidate_rows.sort(key=_rank)
    entries = [_hydrate(conn, r) for r in candidate_rows]
    return entries[0], entries[1:]

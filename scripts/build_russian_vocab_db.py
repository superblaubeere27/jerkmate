#!/usr/bin/env python3
"""Build a SQLite database from Kaikki Russian JSONL data.

The importer stores only normalized fields in SQLite.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Iterable


DEFAULT_INPUT = Path("data/kaikki.org-dictionary-Russian.jsonl")
DEFAULT_OUTPUT = Path("data/russian_vocab.sqlite")


def jdump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def normalize_ipa(ipa: str | None) -> str | None:
    if ipa is None:
        return None
    ipa = ipa.strip()
    if len(ipa) >= 2 and ipa[0] == "[" and ipa[-1] == "]":
        ipa = ipa[1:-1].strip()
    return ipa or None


def normalize_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return str(value)


def normalize_pos(pos: str | None) -> str | None:
    if not pos:
        return None
    pos = pos.strip().lower()
    aliases = {
        "adj": "adjective",
        "adv": "adverb",
        "conj": "conjunction",
        "intj": "interjection",
        "noun": "noun",
        "num": "numeral",
        "part": "particle",
        "prep": "preposition",
        "pron": "pronoun",
        "verb": "verb",
    }
    return aliases.get(pos, pos)


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        PRAGMA foreign_keys = ON;

        CREATE TABLE IF NOT EXISTS entries (
            source_id TEXT PRIMARY KEY,
            source_row INTEGER,
            word TEXT NOT NULL,
            pos TEXT,
            pos_group TEXT,
            lang TEXT,
            lang_code TEXT
        );

        CREATE TABLE IF NOT EXISTS pronunciations (
            entry_source_id TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            ipa TEXT,
            audio_ogg_url TEXT,
            audio_mp3_url TEXT,
            audio TEXT,
            homophone TEXT,
            PRIMARY KEY (entry_source_id, ordinal),
            FOREIGN KEY (entry_source_id) REFERENCES entries(source_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS senses (
            entry_source_id TEXT NOT NULL,
            sense_index INTEGER NOT NULL,
            sense_id TEXT,
            gloss_text TEXT,
            glosses_json TEXT,
            raw_glosses_json TEXT,
            tags_json TEXT,
            links_json TEXT,
            categories_json TEXT,
            topics_json TEXT,
            PRIMARY KEY (entry_source_id, sense_index),
            FOREIGN KEY (entry_source_id) REFERENCES entries(source_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS examples (
            entry_source_id TEXT NOT NULL,
            sense_index INTEGER NOT NULL,
            example_index INTEGER NOT NULL,
            type TEXT,
            text TEXT,
            roman TEXT,
            translation TEXT,
            english TEXT,
            literal_meaning TEXT,
            ref TEXT,
            tags_json TEXT,
            PRIMARY KEY (entry_source_id, sense_index, example_index),
            FOREIGN KEY (entry_source_id, sense_index) REFERENCES senses(entry_source_id, sense_index) ON DELETE CASCADE,
            FOREIGN KEY (entry_source_id) REFERENCES entries(source_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS forms (
            entry_source_id TEXT NOT NULL,
            form_index INTEGER NOT NULL,
            form TEXT,
            roman TEXT,
            source TEXT,
            kind TEXT,
            tags_json TEXT,
            links_json TEXT,
            PRIMARY KEY (entry_source_id, form_index),
            FOREIGN KEY (entry_source_id) REFERENCES entries(source_id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_entries_word ON entries(word);
        CREATE INDEX IF NOT EXISTS idx_entries_pos ON entries(pos);
        CREATE INDEX IF NOT EXISTS idx_entries_pos_group ON entries(pos_group);
        CREATE INDEX IF NOT EXISTS idx_pronunciations_ipa ON pronunciations(ipa);
        CREATE INDEX IF NOT EXISTS idx_senses_gloss_text ON senses(gloss_text);
        CREATE INDEX IF NOT EXISTS idx_forms_form ON forms(form);
        CREATE INDEX IF NOT EXISTS idx_forms_source ON forms(source);
        CREATE INDEX IF NOT EXISTS idx_examples_text ON examples(text);

        -- Case-insensitive and accent-stripped lookups on entry headwords.
        -- Required for matching spaCy lemmas (no accents) against Wiktionary
        -- headwords that may be stored with combining accent marks (U+0301/U+0300).
        CREATE INDEX IF NOT EXISTS idx_entries_word_lower
            ON entries(lower(word));
        CREATE INDEX IF NOT EXISTS idx_entries_word_plain
            ON entries(replace(replace(lower(word), char(769), ''), char(768), ''));

        -- Accent-stripped reverse-forms lookup: allows matching a surface token
        -- like "сумеете" against forms stored as "суме\u0301ете".
        CREATE INDEX IF NOT EXISTS idx_forms_form_plain
            ON forms(replace(replace(lower(form), char(769), ''), char(768), ''));
        """
    )


def _sound_pronunciation_fields(sound: dict[str, Any]) -> dict[str, Any]:
    return {
        "ipa": normalize_ipa(sound.get("ipa") or sound.get("audio-ipa")),
        "audio_ogg_url": normalize_text(sound.get("ogg_url")),
        "audio_mp3_url": normalize_text(sound.get("mp3_url")),
        "audio": normalize_text(sound.get("audio")),
        "homophone": normalize_text(sound.get("homophone")),
    }


def _has_pronunciation_data(row: dict[str, Any]) -> bool:
    return any(row.get(key) is not None for key in ("ipa", "audio_ogg_url", "audio_mp3_url", "audio"))


def extract_pronunciations(sounds: list[dict[str, Any]]) -> Iterable[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for sound in sounds:
        row = _sound_pronunciation_fields(sound)
        if _has_pronunciation_data(row):
            rows.append(row)

    i = 0
    while i < len(rows):
        current = dict(rows[i])
        nxt = rows[i + 1] if i + 1 < len(rows) else None

        # Merge the common Wiktionary pattern of one IPA row followed by one audio row.
        if current.get("ipa") is not None and not any(current.get(k) is not None for k in ("audio_ogg_url", "audio_mp3_url", "audio")):
            if nxt and nxt.get("ipa") is None and any(nxt.get(k) is not None for k in ("audio_ogg_url", "audio_mp3_url", "audio")):
                current["audio_ogg_url"] = nxt.get("audio_ogg_url")
                current["audio_mp3_url"] = nxt.get("audio_mp3_url")
                current["audio"] = nxt.get("audio")
                if current.get("homophone") is None:
                    current["homophone"] = nxt.get("homophone")
                i += 2
                yield current
                continue

        # Handle the reverse ordering as well: audio row first, IPA row second.
        if current.get("ipa") is None and any(current.get(k) is not None for k in ("audio_ogg_url", "audio_mp3_url", "audio")):
            if nxt and nxt.get("ipa") is not None and not any(nxt.get(k) is not None for k in ("audio_ogg_url", "audio_mp3_url", "audio")):
                current["ipa"] = nxt.get("ipa")
                if current.get("homophone") is None:
                    current["homophone"] = nxt.get("homophone")
                i += 2
                yield current
                continue

        yield current
        i += 1


def extract_senses(senses: list[dict[str, Any]]) -> Iterable[dict[str, Any]]:
    for sense in senses:
        glosses = sense.get("glosses") or []
        raw_glosses = sense.get("raw_glosses") or []
        gloss_text = "; ".join(g for g in glosses if isinstance(g, str) and g.strip()) or None
        yield {
            "sense_id": normalize_text(sense.get("id")),
            "gloss_text": gloss_text,
            "glosses_json": jdump(glosses),
            "raw_glosses_json": jdump(raw_glosses),
            "tags_json": jdump(sense.get("tags") or []),
            "links_json": jdump(sense.get("links") or []),
            "categories_json": jdump(sense.get("categories") or []),
            "topics_json": jdump(sense.get("topics") or []),
        }


def extract_examples(sense: dict[str, Any]) -> Iterable[dict[str, Any]]:
    examples = sense.get("examples") or []
    for example in examples:
        yield {
            "type": normalize_text(example.get("type")),
            "text": normalize_text(example.get("text")),
            "roman": normalize_text(example.get("roman")),
            "translation": normalize_text(example.get("translation")),
            "english": normalize_text(example.get("english")),
            "literal_meaning": normalize_text(example.get("literal_meaning")),
            "ref": normalize_text(example.get("ref")),
            "tags_json": jdump(example.get("tags") or []),
        }


def classify_form(form_row: dict[str, Any]) -> str:
    if form_row.get("source") in {"declension", "conjugation"}:
        if form_row.get("form") in {"no-table-tags", "ru-noun-table", "ru-conj", "table-tags"}:
            return "table_meta"
        tags = form_row.get("tags") or []
        if any(tag in {"table-tags", "inflection-template", "class"} for tag in tags):
            return "table_meta"
        return "inflected"
    tags = form_row.get("tags") or []
    if "romanization" in tags:
        return "romanization"
    return "other"


def extract_forms(forms: list[dict[str, Any]]) -> Iterable[dict[str, Any]]:
    for form_row in forms:
        yield {
            "form": normalize_text(form_row.get("form")),
            "roman": normalize_text(form_row.get("roman")),
            "source": normalize_text(form_row.get("source")),
            "kind": classify_form(form_row),
            "tags_json": jdump(form_row.get("tags") or []),
            "links_json": jdump(form_row.get("links") or []),
        }


def stable_source_id(obj: dict[str, Any]) -> str:
    canonical = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "ru:" + hashlib.sha1(canonical.encode("utf-8")).hexdigest()


def iter_jsonl(path: Path, limit: int | None = None):
    with path.open("r", encoding="utf-8") as fh:
        for idx, line in enumerate(fh, start=1):
            if limit is not None and idx > limit:
                break
            line = line.strip()
            if not line:
                continue
            yield idx, json.loads(line)


def build_db(input_path: Path, output_path: Path, limit: int | None = None, overwrite: bool = True) -> None:
    if overwrite and output_path.exists():
        output_path.unlink()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(output_path)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA cache_size=-200000;")
        ensure_schema(conn)

        counts = {
            "entries": 0,
            "pronunciations": 0,
            "senses": 0,
            "examples": 0,
            "forms": 0,
        }

        batch = 0
        batch_size = 1000
        with conn:
            for line_no, obj in iter_jsonl(input_path, limit=limit):
                source_id = stable_source_id(obj)
                word = normalize_text(obj.get("word"))
                if not word:
                    continue

                pos = normalize_text(obj.get("pos"))
                pos_group = normalize_pos(pos)
                lang = normalize_text(obj.get("lang"))
                lang_code = normalize_text(obj.get("lang_code"))
                conn.execute(
                    """
                    INSERT INTO entries (source_id, source_row, word, pos, pos_group, lang, lang_code)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (source_id, line_no, word, pos, pos_group, lang, lang_code),
                )
                counts["entries"] += 1

                sounds = obj.get("sounds") or []
                for ordinal, pronunciation in enumerate(extract_pronunciations(sounds)):
                    conn.execute(
                        """
                        INSERT INTO pronunciations
                            (entry_source_id, ordinal, ipa, audio_ogg_url, audio_mp3_url, audio, homophone)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            source_id,
                            ordinal,
                            pronunciation["ipa"],
                            pronunciation["audio_ogg_url"],
                            pronunciation["audio_mp3_url"],
                            pronunciation["audio"],
                            pronunciation["homophone"],
                        ),
                    )
                    counts["pronunciations"] += 1

                senses = obj.get("senses") or []
                for sense_index, sense in enumerate(senses):
                    sense_row = next(extract_senses([sense]))
                    conn.execute(
                        """
                        INSERT INTO senses
                            (entry_source_id, sense_index, sense_id, gloss_text, glosses_json, raw_glosses_json,
                             tags_json, links_json, categories_json, topics_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            source_id,
                            sense_index,
                            sense_row["sense_id"],
                            sense_row["gloss_text"],
                            sense_row["glosses_json"],
                            sense_row["raw_glosses_json"],
                            sense_row["tags_json"],
                            sense_row["links_json"],
                            sense_row["categories_json"],
                            sense_row["topics_json"],
                        ),
                    )
                    counts["senses"] += 1

                    for example_index, example in enumerate(extract_examples(sense)):
                        conn.execute(
                            """
                            INSERT INTO examples
                                (entry_source_id, sense_index, example_index, type, text, roman, translation,
                                 english, literal_meaning, ref, tags_json)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                source_id,
                                sense_index,
                                example_index,
                                example["type"],
                                example["text"],
                                example["roman"],
                                example["translation"],
                                example["english"],
                                example["literal_meaning"],
                                example["ref"],
                                example["tags_json"],
                            ),
                        )
                        counts["examples"] += 1

                forms = obj.get("forms") or []
                for form_index, form_row in enumerate(extract_forms(forms)):
                    conn.execute(
                        """
                        INSERT INTO forms
                            (entry_source_id, form_index, form, roman, source, kind, tags_json, links_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            source_id,
                            form_index,
                            form_row["form"],
                            form_row["roman"],
                            form_row["source"],
                            form_row["kind"],
                            form_row["tags_json"],
                            form_row["links_json"],
                        ),
                    )
                    counts["forms"] += 1

                batch += 1
                if batch >= batch_size:
                    batch = 0
                    print(
                        f"Processed line {line_no}: entries={counts['entries']} pronunciations={counts['pronunciations']} "
                        f"senses={counts['senses']} examples={counts['examples']} forms={counts['forms']}",
                        flush=True,
                    )

        print(
            "Done: "
            f"entries={counts['entries']} pronunciations={counts['pronunciations']} "
            f"senses={counts['senses']} examples={counts['examples']} forms={counts['forms']}"
        )
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a SQLite Russian vocabulary DB from Kaikki JSONL.")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT, help="Path to the Kaikki JSONL file")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Path to the SQLite database")
    parser.add_argument("--limit", type=int, default=None, help="Import only the first N JSONL lines")
    parser.add_argument(
        "--no-overwrite",
        action="store_true",
        help="Do not delete an existing database before importing",
    )
    args = parser.parse_args()

    build_db(args.input, args.output, limit=args.limit, overwrite=not args.no_overwrite)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

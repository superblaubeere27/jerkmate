# SQLite vocabulary DB research

## Short version
The repo currently contains a prebuilt Russian lexicon SQLite database generated from Kaikki Wiktionary JSONL. It is **word/lexeme-centric**, not token-centric: it stores dictionary entries, pronunciations, senses/meanings, examples, and forms/inflections. It does **not** store NLP parse output, dependency links, or sentence-level analysis of user input. Those need to come from the backend analyzer and then be matched against this lexicon.

## Repo / source of truth
Relevant files:
- `scripts/build_russian_vocab_db.py:62-141` — database schema
- `scripts/build_russian_vocab_db.py:146-195` — pronunciation extraction / merge logic
- `scripts/build_russian_vocab_db.py:198-227` — sense and example extraction
- `scripts/build_russian_vocab_db.py:230-253` — form classification
- `scripts/build_russian_vocab_db.py:272-403` — import loop and row population
- `data/kaikki.org-dictionary-Russian.jsonl` — raw source data
- `data/russian_vocab.sqlite` — generated database used by the app

Repo shape right now is minimal: no backend/frontend app code is present yet, only the DB builder script and data.

## What data is in the SQLite DB
### High-level counts
Observed in `data/russian_vocab.sqlite`:
- `entries`: **441,338**
- `pronunciations`: **457,026**
- `senses`: **491,009**
- `examples`: **29,544**
- `forms`: **2,893,407**
- DB size: about **1.3G**
- Source file size: about **889M**

Language coverage is Russian-only:
- `lang = 'Russian'`
- `lang_code = 'ru'`

### Table structure
#### `entries`
Core lexeme table.
Columns:
- `source_id` — stable hash ID (`ru:<sha1>`)
- `source_row` — original JSONL line number
- `word` — lemma/headword as stored in the source
- `pos` — raw part-of-speech from source
- `pos_group` — normalized POS group
- `lang`, `lang_code`

This is the parent table for everything else.

#### `pronunciations`
Pronunciation/audio rows linked to `entries`.
Columns:
- `entry_source_id`
- `ordinal`
- `ipa`
- `audio_ogg_url`
- `audio_mp3_url`
- `audio`
- `homophone`

Important behavior from the importer:
- it strips surrounding `[...]` from IPA
- it merges the common “IPA row + audio row” pattern into one row when adjacent in the source JSON
- `homophone` exists in the schema but is currently empty in the observed DB

Observed coverage:
- ~437k entries have at least one pronunciation row
- ~3.4k entries have no pronunciation row
- most pronunciation rows are IPA-only; a smaller subset has audio URLs

#### `senses`
Meaning rows linked to `entries`.
Columns:
- `entry_source_id`
- `sense_index`
- `sense_id`
- `gloss_text`
- `glosses_json`
- `raw_glosses_json`
- `tags_json`
- `links_json`
- `categories_json`
- `topics_json`

This is the main meanings/definitions store. It preserves structured source data as JSON text.

Observed coverage:
- every entry has at least one sense
- most senses have `links_json` and `categories_json` data
- `topics_json` is sparse

#### `examples`
Usage examples linked to a specific sense.
Columns:
- `entry_source_id`
- `sense_index`
- `example_index`
- `type`
- `text`
- `roman`
- `translation`
- `english`
- `literal_meaning`
- `ref`
- `tags_json`

Observed coverage:
- only a minority of entries have examples
- examples are much richer for common lexemes, e.g. idioms, quotations, collocations

#### `forms`
Surface forms, inflections, and other related forms.
Columns:
- `entry_source_id`
- `form_index`
- `form`
- `roman`
- `source`
- `kind`
- `tags_json`
- `links_json`

This is the most important table for the inflections tab.

### Normalization / classification logic used by the builder
#### POS normalization
`normalize_pos()` maps abbreviations to grouped POS values:
- `adj -> adjective`
- `adv -> adverb`
- `conj -> conjunction`
- `intj -> interjection`
- `noun -> noun`
- `num -> numeral`
- `part -> particle`
- `prep -> preposition`
- `pron -> pronoun`
- `verb -> verb`

The DB keeps both:
- raw source POS in `entries.pos`
- normalized group in `entries.pos_group`

#### Form classification
`classify_form()` currently splits forms into:
- `table_meta` — table/class/template rows for declension/conjugation
- `inflected` — actual inflected forms from declension/conjugation tables
- `romanization` — romanized variants
- `other` — canonical/derived/related forms not otherwise classified

For declension/conjugation sources, `table_meta` is detected when:
- `form` is one of: `no-table-tags`, `ru-noun-table`, `ru-conj`, `table-tags`
- or tags contain `table-tags`, `inflection-template`, `class`

### Source JSONL contains more than the SQLite DB
Observed on the raw JSONL entries, the source has additional top-level fields that are **not** imported into SQLite:
- `etymology_text`
- `etymology_templates`
- `descendants`
- `derived`
- `hypernyms`
- `hyponyms`
- `holonyms`
- `related`
- `head_templates`
- plus the imported `word`, `pos`, `lang`, `lang_code`, `sounds`, `senses`, `forms`

So the SQLite DB is a curated subset of Kaikki data, not a full mirror.

## Important data patterns for the WebUI
### 1) One surface word can map to many entries
The DB is not 1 word = 1 row.
Examples from the data:
- `все` has 10 entries across `det`, `pron`, `adv`, `adj`, `intj`
- `весь` has 7 entries across several POS
- `да` appears in multiple POS categories

So the backend needs to return **candidate entries** for a token, then rank/disambiguate them using NLP context.

### 2) Entries are Russian lexemes, but forms are richer
The `entries.word` field is usually the lemma/headword. The `forms` table often contains:
- accented canonical forms
- declension/conjugation tables
- romanizations
- derivational / related forms

Examples:
- `собака` entry:
  - `word = собака`
  - forms include canonical `соба́ка`, romanization `sobáka`, and declension rows like `соба́ке`, `соба́ками`
- `быть` entry:
  - has irregular conjugation forms plus table metadata rows
- `большой` entry:
  - includes comparative/superlative/adverbial variants in `kind='other'` and adjective declension in `source='declension'`

### 3) Most useful inflection data is flat, not already table-shaped
The DB stores inflection rows as a flat list with tags, not as ready-made tables.
For display, the backend should group by:
- entry
- `forms.source` (`declension` vs `conjugation`)
- `forms.kind`
- `forms.tags_json`

The metadata rows (`kind='table_meta'`) should usually be hidden from users but used to label the table/class.

### 4) Meanings are already structured enough for a meanings tab
Each sense has:
- gloss text / list of glosses
- raw glosses
- tags
- semantic links
- categories
- topics
- examples tied to that specific sense

This is enough for a strong tab showing:
- gloss/definition
- tags like colloquial/figurative/archaic/etc.
- semantic links
- usage examples grouped under each sense

## Concrete backend structure plan
### Recommended API object model
Return a token analysis object that joins NLP output with lexicon data, roughly:

```python
TokenAnalysis = {
  "surface": str,
  "lemma": str | None,
  "pos": str | None,
  "morph": {...},           # from NLP
  "dependency": {...},      # from NLP
  "candidates": [EntryMatch...]
}

EntryMatch = {
  "entry": {
    "source_id": str,
    "word": str,
    "pos": str,
    "pos_group": str,
    "pronunciations": [...],
    "senses": [...],
    "forms": [...]
  },
  "match": {
    "exact_word_match": bool,
    "matched_form": str | None,
    "matched_form_tags": [...],
    "match_kind": "lemma" | "inflected_form" | "related_form"
  },
  "score": float
}
```

### UI tab mapping
#### Top header
Show:
- lemma / base word
- POS group or POS label
- optional IPA if available

#### `Meanings` tab
Use:
- `senses.gloss_text`
- `senses.tags_json`
- `senses.categories_json`
- `senses.topics_json`
- `examples` grouped under each sense

#### `Analysis` tab
This tab should combine NLP output + DB match metadata. Good fields to show:
- surface word
- lemma chosen by NLP
- POS and morph features from NLP
- whether it matched the lemma directly or via inflected form
- matched form(s) and form tags
- pronunciation / IPA
- ambiguity count / alternate candidate entries
- dependency relation and head word from NLP
- token index/span in the original text

#### `Inflections` tab
Build one or more tables from `forms`:
- primary tables: `kind='inflected'` and `source in ('declension', 'conjugation')`
- use `table_meta` rows as labels / grammar-class hints
- optionally show `kind='other'` rows in a secondary “related forms” section, not as the main inflection paradigm

## Constraints / caveats
- The DB does not contain the NLP parse graph, so word-function/dependency info must come from the backend analyzer.
- `forms` is intentionally noisy: it includes romanizations, derivations, abbreviations, and metadata rows, so the backend must filter before displaying.
- Many tokens are ambiguous across POS, so a single lookup by surface word is not enough.
- Some entries have no forms or no pronunciations, so the UI must degrade gracefully.
- The imported DB is not a full Kaikki export; etymology and relation graphs are not present unless added later.

## Suggested implementation direction
1. Build a lookup layer that can search by lemma and by surface form.
2. Return all candidate entries for a token, ranked by NLP context.
3. For the selected candidate, hydrate meanings/examples/pronunciations/forms from SQLite.
4. Convert flat forms into grouped inflection tables at response time.
5. Keep the JSON columns as-is for now; they already preserve rich structured source metadata.

## Validation ideas for the next agent
- Verify lookups for several examples: noun (`собака`), verb (`быть`), adjective (`большой`), and ambiguous words like `все`.
- Confirm a token can return multiple candidate entries.
- Confirm inflection tables are built from `forms.source` + `forms.tags_json` and not from raw `other` rows.
- Confirm `meanings` and `examples` still render when pronunciation/forms are missing.

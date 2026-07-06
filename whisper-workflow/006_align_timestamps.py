#!/usr/bin/env python3
"""
006_align_timestamps.py

Reads output-cuda-test/kap1-enriched.jsonl and aligns the LLM-generated sentences
(and their parts) to the input chunk timestamps.

Algorithm overview per JSONL line:
  1. Build the full input text by concatenating chunk texts; record each chunk's
     character range and timestamp.
  2. Build the full LLM text by joining sentence texts with spaces; record each
     sentence's character range in the full LLM text.
  3. Use word-level difflib.SequenceMatcher to align the full LLM text to the
     full input text. This produces a mapping from LLM word index → input word
     index even when the texts differ (corrections, rephrasing, etc.).
  4. For each LLM sentence, find its word range in the LLM text, map it through
     the alignment to an input word range, then map that to chunk timestamps.
  5. If multiple LLM sentences map to the same input chunk range (or overlapping
     ranges), merge them into one output entry.
  6. For each (possibly merged) entry, align every part's `phrase` to the
     sentence text to produce character-offset [start, end] alignments.

Output: JSONL with schema:
  {
    "sentence": str,
    "timestamp": [float, float],
    "translation": str,
    "parts": [
      {
        "phrase": str,
        "translation": str,
        "role": str,
        "alignment": [int, int],   // [start_char, end_char] in sentence
        "lemma": str               // optional, only present in input
      },
      ...
    ]
  }
"""

import json
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path

INPUT = Path("output-cuda-test/kap1-enriched.jsonl")
OUTPUT = Path("006_aligned_output.jsonl")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def extract_words(text: str) -> list[tuple[str, int, int]]:
    """Return list of (word_text, char_start, char_end) for each whitespace-delimited token."""
    words: list[tuple[str, int, int]] = []
    for m in re.finditer(r'\S+', text):
        words.append((m.group(), m.start(), m.end()))
    return words


def get_chunk_for_char(char_pos: int, chunks_with_ranges: list[dict]) -> dict:
    """Return the chunk whose char range contains *char_pos* (or the last chunk as fallback)."""
    for ci in chunks_with_ranges:
        if ci["char_start"] <= char_pos < ci["char_end"]:
            return ci
    return chunks_with_ranges[-1]


# Latin → Cyrillic homoglyph map for Russian text
_LATIN_TO_CYRILLIC = str.maketrans({
    'a': 'а',  # Latin a → Cyrillic а
    'e': 'е',  # Latin e → Cyrillic е
    'o': 'о',  # Latin o → Cyrillic о
    'c': 'с',  # Latin c → Cyrillic с
    'p': 'р',  # Latin p → Cyrillic р
    'x': 'х',  # Latin x → Cyrillic х
    'y': 'у',  # Latin y → Cyrillic у
    'l': 'л',  # Latin l → Cyrillic л
    'A': 'А',
    'E': 'Е',
    'O': 'О',
    'C': 'С',
    'P': 'Р',
    'X': 'Х',
    'Y': 'У',
    'L': 'Л',
})


def _normalize(text: str) -> str:
    """Lowercase and map Latin homoglyphs to Cyrillic for fuzzy matching."""
    return text.lower().translate(_LATIN_TO_CYRILLIC)


def find_phrase_in_text_case_insensitive(
    phrase: str, text: str, start_pos: int = 0
) -> tuple[int, int] | None:
    """
    Find *phrase* in *text* starting at *start_pos*, case-insensitively
    and with Latin/Cyrillic homoglyph normalization (handles LLM typos
    like Latin 'o' instead of Cyrillic 'о').
    Returns (start, end) character offsets into the original *text*,
    or None if not found.
    """
    text_norm = _normalize(text)
    phrase_norm = _normalize(phrase)
    idx = text_norm.find(phrase_norm, start_pos)
    if idx >= 0:
        return (idx, idx + len(phrase))
    return None


def align_words_to_words(
    input_words: list[tuple[str, int, int]],
    llm_words: list[tuple[str, int, int]],
) -> dict[int, int]:
    """
    Use SequenceMatcher on lower-cased word texts to build a mapping:
      llm_word_index -> input_word_index
    Returns a (possibly sparse) dict.
    """
    input_norm = [w[0].lower() for w in input_words]
    llm_norm = [w[0].lower() for w in llm_words]

    matcher = SequenceMatcher(None, input_norm, llm_norm)
    mapping: dict[int, int] = {}
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(j2 - j1):
                mapping[j1 + k] = i1 + k
    return mapping


# ---------------------------------------------------------------------------
# per-line processing
# ---------------------------------------------------------------------------

def process_line(data: dict) -> list[dict]:
    """Process one JSON object and return 0+ output entries."""

    input_data = data["input"]
    llm_data = data["llm"]
    chunks: list[dict] = input_data["chunks"]
    sentences: list[dict] = llm_data["output"]

    # ---- 1. Build full input text + chunk char ranges ----
    full_input = ""
    chunks_with_ranges: list[dict] = []
    for ch in chunks:
        cs = len(full_input)
        full_input += ch["text"]
        ce = len(full_input)
        chunks_with_ranges.append({
            "timestamp": ch["timestamp"],
            "char_start": cs,
            "char_end": ce,
        })

    input_words = extract_words(full_input)

    # ---- 2. Build full LLM text + per-sentence char ranges ----
    full_llm = ""
    sentence_ranges: list[tuple[int, int]] = []  # (start, end) in full_llm
    for s in sentences:
        sep = " " if full_llm else ""
        s_start = len(full_llm) + len(sep)
        full_llm += sep + s["sentence"]
        s_end = len(full_llm)
        sentence_ranges.append((s_start, s_end))

    llm_words = extract_words(full_llm)

    # ---- 3. Word-level alignment ----
    word_mapping = align_words_to_words(input_words, llm_words)

    # ---- 4. Assign timestamps to each LLM sentence ----
    sentence_assignments: list[dict] = []
    for s_idx, s in enumerate(sentences):
        s_start, s_end = sentence_ranges[s_idx]

        # Which LLM-word indices belong to this sentence?
        llm_indices = [
            wi for wi, (_, ws, we) in enumerate(llm_words)
            if ws >= s_start and we <= s_end
        ]

        # Map to input-word indices
        input_indices = []
        for li in llm_indices:
            if li in word_mapping:
                input_indices.append(word_mapping[li])

        timestamp: list[float] | None = None
        if input_indices:
            # Map first/last input word to chunks
            first_inp = input_words[min(input_indices)]
            last_inp = input_words[max(input_indices)]
            first_chunk = get_chunk_for_char(first_inp[1], chunks_with_ranges)
            last_chunk = get_chunk_for_char(last_inp[2] - 1, chunks_with_ranges)
            timestamp = [first_chunk["timestamp"][0], last_chunk["timestamp"][1]]
        else:
            # Fallback: fuzzy substring search on normalized text
            s_clean = re.sub(r"[^\w\s]", "", s["sentence"]).strip().lower()
            inp_clean = re.sub(r"[^\w\s]", "", full_input).strip().lower()
            pos = inp_clean.find(s_clean)
            if pos >= 0 and inp_clean:
                # Map approximate char position back to chunks
                # Approximate: pos maps to ~ same ratio in full_input
                ratio = pos / max(len(inp_clean), 1)
                approx_char = int(ratio * max(len(full_input), 1))
                # But also try the end
                end_ratio = (pos + len(s_clean)) / max(len(inp_clean), 1)
                approx_end_char = int(end_ratio * max(len(full_input), 1))
                fch = get_chunk_for_char(min(approx_char, len(full_input) - 1), chunks_with_ranges)
                ech = get_chunk_for_char(min(approx_end_char, len(full_input) - 1), chunks_with_ranges)
                timestamp = [fch["timestamp"][0], ech["timestamp"][1]]
            else:
                # Last resort: use the overall input timestamp
                timestamp = [chunks[0]["timestamp"][0], chunks[-1]["timestamp"][1]]

        sentence_assignments.append({
            "sentence": s["sentence"],
            "translation": s["translation"],
            "parts": s["parts"],
            "timestamp": timestamp,
        })

    # ---- 5. Merge sentences that share the same timestamp ----
    # Group by timestamp tuple
    groups: dict[tuple[float, float], list[dict]] = {}
    for sa in sentence_assignments:
        key = (sa["timestamp"][0], sa["timestamp"][1])
        groups.setdefault(key, []).append(sa)

    # ---- 6. Build output entries (with part alignment) ----
    results: list[dict] = []
    for ts_key, sas in groups.items():
        if len(sas) == 1:
            sentence_text = sas[0]["sentence"]
            translation_text = sas[0]["translation"]
            parts_list = sas[0]["parts"]
        else:
            # Merge multiple sentences into one
            parts = []
            sentences_text = []
            translations = []
            for sa in sas:
                if sentences_text:
                    sentences_text.append(" ")
                sentences_text.append(sa["sentence"])
                if translations:
                    translations.append(" ")
                translations.append(sa["translation"])
                parts.extend(sa["parts"])
            sentence_text = "".join(sentences_text)
            translation_text = "".join(translations)
            parts_list = parts

        # Align parts to sentence_text
        #
        # Strategy: two-pass matching.
        # Pass 1 — sequential (advancing search_pos) for most parts.
        # Pass 2 — for parts that failed in Pass 1, search the whole
        # sentence from position 0 (case-insensitive).  This handles
        # overlapping phrases (e.g. individual words + a longer idiom
        # that encompasses them).
        #
        aligned_parts: list[dict] = []
        pass1_results: list[tuple[int, int] | None] = []
        search_pos = 0
        claimed_ranges: list[tuple[int, int]] = []

        def _range_overlaps(start: int, end: int, claimed: list[tuple[int, int]]) -> bool:
            return any(not (end <= cs or start >= ce) for cs, ce in claimed)

        # Pass 1
        for part in parts_list:
            phrase = part["phrase"]
            result = None
            pos = search_pos
            while True:
                r = find_phrase_in_text_case_insensitive(phrase, sentence_text, pos)
                if r is None:
                    break
                if not _range_overlaps(r[0], r[1], claimed_ranges):
                    result = r
                    break
                pos = r[1]  # try next occurrence
            pass1_results.append(result)
            if result is not None:
                claimed_ranges.append(result)
                claimed_ranges.sort()
                search_pos = result[1]

        # Pass 2 — retry failed parts with a full search from the beginning.
        # Allow overlaps since some parts (e.g. idioms) encompass earlier
        # individual word parts.
        for i, part in enumerate(parts_list):
            if pass1_results[i] is not None:
                continue
            phrase = part["phrase"]
            r = find_phrase_in_text_case_insensitive(phrase, sentence_text, 0)
            if r is not None:
                pass1_results[i] = r
                claimed_ranges.append(r)
                claimed_ranges.sort()

        # Build output
        for i, part in enumerate(parts_list):
            result = pass1_results[i]
            aligned: dict[str, object] = {
                "phrase": part["phrase"],
                "translation": part.get("translation", ""),
                "role": part.get("role", ""),
            }
            if result is not None:
                aligned["alignment"] = [result[0], result[1]]
            if "lemma" in part:
                aligned["lemma"] = part["lemma"]
            aligned_parts.append(aligned)

        results.append({
            "sentence": sentence_text,
            "timestamp": [ts_key[0], ts_key[1]],
            "translation": translation_text,
            "parts": aligned_parts,
        })

    return results


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main() -> None:
    with open(INPUT, encoding="utf-8") as f:
        lines = [ln.strip() for ln in f if ln.strip()]

    all_results: list[dict] = []
    for line_idx, line in enumerate(lines):
        data = json.loads(line)
        entries = process_line(data)
        all_results.extend(entries)

    with open(OUTPUT, "w", encoding="utf-8") as f:
        for entry in all_results:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    print(f"Processed {len(lines)} input lines → {len(all_results)} output entries")
    print(f"Output written to {OUTPUT}")


if __name__ == "__main__":
    main()
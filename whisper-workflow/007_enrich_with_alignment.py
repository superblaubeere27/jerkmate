#!/usr/bin/env python3
"""
007_enrich_with_alignment.py
============================
Takes output-cuda-test/kap1-enriched.jsonl and further enriches it with
word-level timing info from output-cuda-test/kap1-aligned.json.

Strategy
--------
The enriched JSONL contains both the ORIGINAL input text (input.chunks)
and the CORRECTED/annotated LLM output (llm.output[*].parts[*].phrase).
The aligned JSON contains word-level timing for the original text.

The alignment works in two phases:

Phase 1 — Map original words → timing (positional matching)
  The input.chunks text matches the aligned word_segments exactly.
  We tokenize both and walk them in lockstep, matching each original word
  to the nearest timeline entry that shares the same normalised form.

Phase 2 — Map LLM words → original words → timing (fuzzy + proximity)
  For each LLM phrase word (possibly corrected), search the original word
  list within a proximity window around a moving cursor, using:
  - exact normalised match (preferred)
  - fuzzy similarity ratio (>0.55)
  - edit distance fallback (<3)

Output
------
A single JSON file (007_enriched_with_timing.json).
"""

import json
import re
import sys
from pathlib import Path
from difflib import SequenceMatcher

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
ALIGNED_PATH = Path("output-cuda-test/kap1-aligned.json")
ENRICHED_PATH = Path("output-cuda-test/kap1-enriched.jsonl")
OUTPUT_PATH = Path("output-cuda-test/007_enriched_with_timing.json")

MIN_SIMILARITY = 0.55
MAX_EDIT_DISTANCE = 3

# Minimum alignment score to accept as reliable.
# The alignment system failed for many words; only keep those with
# a positive score (>= tiny epsilon).  Negative scores mean the
# forced alignment produced garbage.
MIN_SCORE_THRESHOLD = 1e-10


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def normalise_word(w: str) -> str:
    """Lower-case, strip leading/trailing non-word characters."""
    return re.sub(r'^[^\w]*|[^\w]*$', '', w).strip().lower()


def edit_distance(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a):
        curr = [i + 1]
        for j, cb in enumerate(b):
            curr.append(min(curr[j] + 1, prev[j + 1] + 1, prev[j] + (ca != cb)))
        prev = curr
    return prev[-1]


def similarity_ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def tokenise(text: str) -> list[str]:
    return re.findall(r"[^\s]+", text)


# ---------------------------------------------------------------------------
# 1. Build flat word timeline
# ---------------------------------------------------------------------------

def load_timeline(aligned_path: Path) -> list[dict]:
    """Load and merge word_segments + unmatched_words, sorted by time."""
    with open(aligned_path, encoding="utf-8") as f:
        aligned = json.load(f)

    timeline: list[dict] = []
    for ws in aligned.get("word_segments", []):
        timeline.append({
            "word": ws["word"],
            "start": ws["start"],
            "end": ws["end"],
            "score": ws["score"],
        })
    for uw in aligned.get("unmatched_words", []):
        timeline.append({
            "word": uw["text"],
            "start": uw["start"],
            "end": uw["end"],
            "score": uw["score"],
        })
    timeline.sort(key=lambda x: (x["start"], x["end"]))
    return timeline


# ---------------------------------------------------------------------------
# 2. Phase 1 — map original (input.chunks) words to timeline
# ---------------------------------------------------------------------------

def build_original_word_list(timeline: list[dict],
                              entry: dict) -> list[dict]:
    """
    Tokenize the input.chunks text (original, un-corrected) and match
    each word 1-to-1 against the timeline by exact normalised form.

    Only keeps timing when the alignment score is above MIN_SCORE_THRESHOLD.
    If the score is too low (failed alignment), the timing fields are None.
    """
    orig_tokens: list[str] = []
    for chunk in entry["input"]["chunks"]:
        orig_tokens.extend(tokenise(chunk["text"]))

    entry_start = entry["input"]["timestamp"][0]

    matched: list[dict] = []
    ti = 0
    n = len(timeline)

    # Advance ti to near this entry's start time
    while ti < n and timeline[ti]["start"] < entry_start - 1.0:
        ti += 1
    if ti > 0:
        ti -= 1

    for ot in orig_tokens:
        ot_norm = normalise_word(ot)
        if not ot_norm:
            matched.append({"word": ot, "start": None, "end": None, "score": None})
            continue

        found = False
        for offset in range(25):
            idx = ti + offset
            if idx >= n:
                break
            tw_norm = normalise_word(timeline[idx]["word"])
            if tw_norm == ot_norm:
                tw = timeline[idx]
                # Only accept timing if the alignment score is reliable
                if tw["score"] is not None and tw["score"] >= MIN_SCORE_THRESHOLD:
                    matched.append({
                        "word": tw["word"],
                        "start": tw["start"],
                        "end": tw["end"],
                        "score": tw["score"],
                    })
                else:
                    matched.append({"word": ot, "start": None, "end": None, "score": None})
                ti = idx + 1
                found = True
                break

        if not found:
            matched.append({"word": ot, "start": None, "end": None, "score": None})

    return matched


# ---------------------------------------------------------------------------
# 3. Phase 2 — fuzzy-match LLM words to original word list
# ---------------------------------------------------------------------------

def build_llm_word_timings(orig_word_list: list[dict],
                           entry: dict) -> list[list[list[dict | None]]]:
    """
    Proximity-based fuzzy matching.  Processes words in LLM-sentence order
    with a sliding cursor over orig_word_list to handle repeated words.

    Only returns timing when the aligned original word has a reliable score
    (>= MIN_SCORE_THRESHOLD).
    """
    WINDOW = 40
    all_timings: list[list[list[dict | None]]] = []
    cursor = 0
    n_orig = len(orig_word_list)

    for sent in entry["llm"]["output"]:
        parts = sent.get("parts", [])
        sent_timings: list[list[dict | None]] = []

        for part in parts:
            phrase_text = part.get("phrase", "").strip()
            if not phrase_text:
                sent_timings.append([])
                continue

            pwords = tokenise(phrase_text)
            part_timings: list[dict | None] = []

            for pw in pwords:
                pw_norm = normalise_word(pw)
                if not pw_norm:
                    part_timings.append(None)
                    continue

                best_idx = -1
                best_score = 0.0
                best_dist = 999
                search_end = min(n_orig, cursor + WINDOW)

                # Helper to score a candidate — only considers words with
                # reliable timing (start is not None and score >= threshold)
                def score_word(idx: int) -> tuple[float, int]:
                    ow = orig_word_list[idx]
                    if ow["start"] is None or ow["score"] is None or ow["score"] < MIN_SCORE_THRESHOLD:
                        return (0.0, 999)
                    ow_norm = normalise_word(ow["word"])
                    if not ow_norm:
                        return (0.0, 999)
                    if ow_norm == pw_norm:
                        return (1.0, 0)
                    sim = similarity_ratio(ow_norm, pw_norm)
                    dist = edit_distance(ow_norm, pw_norm)
                    return (sim, dist)

                # Forward-only search.  If the LLM reordered sentences,
                # words won't be found forward → None (dropped alignment).
                for oi in range(cursor, search_end):
                    sim, dist = score_word(oi)
                    if sim == 1.0:
                        best_score, best_dist, best_idx = 1.0, 0, oi
                        break
                    if sim >= MIN_SIMILARITY and (sim > best_score or (sim == best_score and dist < best_dist)):
                        best_score, best_dist, best_idx = sim, dist, oi

                # Edit-distance fallback (forward only)
                if best_idx < 0 or best_score < MIN_SIMILARITY:
                    for oi in range(cursor, search_end):
                        sim, dist = score_word(oi)
                        if dist <= MAX_EDIT_DISTANCE and dist < best_dist:
                            best_dist, best_score, best_idx = dist, sim, oi

                if best_idx >= 0:
                    entry_timing = orig_word_list[best_idx]
                    part_timings.append({
                        "word": pw,
                        "start": entry_timing["start"],
                        "end": entry_timing["end"],
                        "score": entry_timing["score"],
                    })
                    cursor = best_idx + 1
                else:
                    part_timings.append(None)
                    cursor = min(cursor + 2, n_orig)

            sent_timings.append(part_timings)
        all_timings.append(sent_timings)

    return all_timings


# ---------------------------------------------------------------------------
# 4. Main processing
# ---------------------------------------------------------------------------

def process(timeline: list[dict]) -> list[dict]:
    with open(ENRICHED_PATH, encoding="utf-8") as f:
        entries = [json.loads(line) for line in f]

    # Global monotonicity: time must only move forward from start to end
    # of the file. Track the last-seen end time and discard any timing
    # that would go backwards.
    last_end_time = -1.0

    for entry_idx, entry in enumerate(entries):
        orig_word_list = build_original_word_list(timeline, entry)
        ow_matched = sum(1 for w in orig_word_list if w["start"] is not None)
        print(f"Entry {entry_idx}: {ow_matched}/{len(orig_word_list)} original words have timing")

        llm_timings = build_llm_word_timings(orig_word_list, entry)

        total_llm = 0
        matched_llm = 0
        for sent_idx, sent in enumerate(entry["llm"]["output"]):
            parts = sent.get("parts", [])
            for part_idx, part in enumerate(parts):
                if sent_idx < len(llm_timings) and part_idx < len(llm_timings[sent_idx]):
                    raw_word_timing = llm_timings[sent_idx][part_idx]

                    # Enforce monotonicity: if a word's timing goes
                    # backwards relative to the last good end time,
                    # set it to None.
                    # Also drop zero-duration segments (start == end)
                    # — these have no meaningful timing.
                    cleaned: list[dict] = []
                    for m in raw_word_timing:
                        if m is not None and m["start"] >= last_end_time - 0.01 and m["end"] > m["start"]:
                            cleaned.append(m)
                            last_end_time = max(last_end_time, m["end"])


                    part["word_timing"] = cleaned
                    total_llm += len(cleaned)
                    matched_llm += sum(1 for t in cleaned if t is not None)
                else:
                    part["word_timing"] = []

        pct = matched_llm * 100 // total_llm if total_llm else 0
        print(f"         → LLM words matched: {matched_llm}/{total_llm} ({pct}%)")

    return entries


# ---------------------------------------------------------------------------
# 5. Entry point
# ---------------------------------------------------------------------------

def main():
    if not ALIGNED_PATH.exists():
        print(f"ERROR: {ALIGNED_PATH} not found", file=sys.stderr)
        sys.exit(1)
    if not ENRICHED_PATH.exists():
        print(f"ERROR: {ENRICHED_PATH} not found", file=sys.stderr)
        sys.exit(1)

    print(f"Loading word timeline from {ALIGNED_PATH} ...")
    timeline = load_timeline(ALIGNED_PATH)
    print(f"  → {len(timeline)} word entries in timeline")

    print(f"Processing {ENRICHED_PATH} ...")
    results = process(timeline)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print(f"\nWritten {OUTPUT_PATH}")
    print(f"  → {len(results)} entries enriched with word-level timing")


if __name__ == "__main__":
    main()
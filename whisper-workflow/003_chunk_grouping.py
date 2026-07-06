#!/usr/bin/env python3
"""
003_chunk_grouping.py

Reads output-cuda-test/kap1.json (whisper chunks with timestamps),
groups chunks into larger "chunk-chunks" using the rule:
  Keep adding chunks while the current chunk does NOT end with '.'
  OR fewer than MIN_WORDS words have been accumulated in the group.
  Finalize the group when:
    - the last chunk ends with '.' AND word_count >= MIN_WORDS, OR
    - word_count >= MAX_WORDS (hard split, regardless of punctuation).

Each output record preserves every original chunk's text and timestamp
under a "chunks" array.

Writes the groups to a JSONL file and prints a word-count distribution.
"""

import json
from pathlib import Path

INPUT = Path("output-cuda-test/kap1.json")
OUTPUT = Path("output-cuda-test/kap1-groups.jsonl")
MIN_WORDS = 30
MAX_WORDS = 80


def load_chunks(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return data["chunks"]


def chunks_into_groups(chunks: list[dict], min_words: int, max_words: int):
    """Group chunks. Finalize when sentence ends (period) with >= min_words,
    OR immediately when word_count >= max_words."""
    groups: list[list[dict]] = []
    current: list[dict] = []

    for chunk in chunks:
        current.append(chunk)
        text = chunk.get("text", "")
        word_count = sum(len(c["text"].split()) for c in current)

        # Hard split: hit or passed the max, finalize immediately
        if word_count >= max_words:
            groups.append(current)
            current = []
        # Soft split: sentence ends and we have enough words
        elif text.rstrip().endswith(".") and word_count >= min_words:
            groups.append(current)
            current = []

    if current:
        groups.append(current)

    return groups


def group_to_record(group: list[dict]) -> dict:
    """Package a group of chunks, preserving each original chunk's text and timestamp."""
    texts = [c["text"] for c in group]
    word_count = len("".join(texts).split())
    return {
        "chunks": group,
        "num_chunks": len(group),
        "word_count": word_count,
        "timestamp": [group[0]["timestamp"][0], group[-1]["timestamp"][1]],
        "text": "".join(texts),
    }


def print_statistics(groups: list[dict]):
    """Print distribution of word counts across groups."""
    word_counts = [g["word_count"] for g in groups]
    if not word_counts:
        print("No groups found.")
        return

    min_w = min(word_counts)
    max_w = max(word_counts)
    avg_w = sum(word_counts) / len(word_counts)

    print(f"{'='*50}")
    print(f"  Chunk-group statistics")
    print(f"{'='*50}")
    print(f"  Total groups:        {len(groups)}")
    print(f"  Min words per group: {min_w}")
    print(f"  Max words per group: {max_w}")
    print(f"  Avg words per group: {avg_w:.1f}")
    print()

    # Bucketed distribution
    buckets = [(0, 10), (10, 20), (20, 30), (30, 50), (50, 75),
               (75, 100), (100, 150), (150, 200), (200, 500)]
    print(f"  {'Bucket':>15s}  {'Count':>7s}  {'%':>6s}")
    print(f"  {'-'*15}  {'-'*7}  {'-'*6}")
    for lo, hi in buckets:
        cnt = sum(1 for w in word_counts if lo <= w < hi)
        if cnt:
            print(f"  {f'{lo}-{hi}':>15s}  {cnt:>7d}  {cnt/len(word_counts)*100:>5.1f}%")

    # Tail bucket for the rest
    last_hi = buckets[-1][1]
    cnt = sum(1 for w in word_counts if w >= last_hi)
    if cnt:
        print(f"  {f'{last_hi}+':>15s}  {cnt:>7d}  {cnt/len(word_counts)*100:>5.1f}%")

    print()
    # Per-group detail
    print(f"  Per-group word counts: {word_counts}")
    print(f"  Per-group chunk counts: {[g['num_chunks'] for g in groups]}")
    print()


def main():
    chunks = load_chunks(INPUT)
    print(f"Read {len(chunks)} chunks from {INPUT}\n")

    groups = chunks_into_groups(chunks, MIN_WORDS, MAX_WORDS)
    records = [group_to_record(g) for g in groups]

    # Write JSONL
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT, "w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    print(f"Wrote {len(records)} groups to {OUTPUT}\n")

    print_statistics(records)


if __name__ == "__main__":
    main()
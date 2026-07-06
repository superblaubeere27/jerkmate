#!/usr/bin/env python3
"""
Forced alignment with whisperX.

Takes sentence-level timestamp JSON/JSONL input and runs forced alignment
via a Wav2Vec2 model to produce word-level timestamps.

Input can be:
  - A JSON file with a "chunks" array (each chunk has "timestamp" and "text")
  - A JSONL file where each line is a JSON object with "sentence" and "timestamp"

Output is a new JSON that contains everything from the input transcription
plus an additional "words" array on each chunk.

Usage:
  python3 align.py --json output-cuda-test/006_aligned_output.jsonl --audio kap1.mp3
  python3 align.py --json output-cuda-test/kap1.json --audio kap1.mp3 --language ru
  python3 align.py --json output/kap1.json --audio kap1.mp3 --device cuda
"""

import argparse
import json
import os
import sys
import time

os.environ.setdefault("HF_HUB_OFFLINE", "1")


def load_alignment_model(language_code: str, device: str, model_name: str | None = None):
    """Load a Wav2Vec2 forced-alignment model via whisperX."""
    import whisperx

    # Respect offline mode: if HF_HUB_OFFLINE=1, don't attempt downloads
    model_cache_only = os.environ.get("HF_HUB_OFFLINE", "0") == "1"

    print(f"[*] Loading alignment model for language '{language_code}' ...", flush=True)
    if model_name:
        print(f"    Model: {model_name}", flush=True)
    print(f"    Cache-only: {model_cache_only}", flush=True)
    model, metadata = whisperx.load_align_model(
        language_code=language_code,
        device=device,
        model_name=model_name,
        model_cache_only=model_cache_only,
    )
    print(f"    Type: {metadata['type']}  |  Vocab size: {len(metadata['dictionary'])}", flush=True)
    return model, metadata


def run_alignment(
    segments: list[dict],
    audio_path: str,
    model,
    metadata: dict,
    device: str,
) -> dict:
    """Run whisperX forced alignment on the given segments.

    Args:
        segments: List of dicts with keys "start" (float), "end" (float), "text" (str).
        audio_path: Path to the original audio file.
        model: Wav2Vec2 model from load_alignment_model().
        metadata: Metadata from load_alignment_model().
        device: Device string (e.g. "cuda" or "cpu").

    Returns:
        The aligned result dict with "segments" (list of aligned segments containing words).
    """
    import whisperx

    print(f"[*] Running forced alignment on {len(segments)} segments ...", flush=True)
    start = time.time()

    result = whisperx.align(
        transcript=segments,
        model=model,
        align_model_metadata=metadata,
        audio=audio_path,
        device=device,
        return_char_alignments=False,
    )

    elapsed = time.time() - start
    n_words = len(result.get("word_segments", []))
    print(f"[✓] Aligned {n_words} words in {elapsed:.1f}s", flush=True)
    return result


def load_jsonl(path: str) -> dict:
    """Read a JSONL file and convert it to the internal chunk-based format.

    Each line of the JSONL is expected to have:
      - "sentence" (str): the text
      - "timestamp" (list[float, float]): [start, end] in seconds

    Returns a dict with a "chunks" key (list of chunks) and "source" metadata.
    """
    chunks = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            ts = record.get("timestamp", [None, None])
            text = record.get("sentence", "").strip()
            if ts[0] is not None and ts[1] is not None and text:
                chunks.append({
                    "start": ts[0],
                    "end": ts[1],
                    "text": text,
                    "timestamp": [ts[0], ts[1]],
                })
    return {"chunks": chunks, "source": "jsonl"}


def segments_from_transcription(data: dict) -> list[dict]:
    """Convert transcription JSON chunks to the format expected by whisperX.align()."""
    segments = []
    for chunk in data.get("chunks", []):
        ts = chunk.get("timestamp", [None, None])
        text = chunk.get("text", "").strip()
        if ts[0] is not None and ts[1] is not None and text:
            segments.append({
                "start": ts[0],
                "end": ts[1],
                "text": text,
            })
    return segments


def merge_alignment(original_data: dict, aligned: dict) -> dict:
    """Merge word-level alignment data back into the original transcription JSON.

    Returns a new dict with the same top-level keys plus alignment info.
    """
    aligned_segments = aligned.get("segments", [])
    word_segments = aligned.get("word_segments", [])

    # Build a map: chunk index → list of words
    # The aligned segments may be split/rearranged, so we match by approximate
    # start time and text prefix.
    chunk_words_map: dict[int, list[dict]] = {i: [] for i in range(len(original_data["chunks"]))}

    # Match aligned segments back to original chunks by start time proximity
    for aligned_seg in aligned_segments:
        a_start = aligned_seg["start"]
        a_text = aligned_seg.get("text", "").strip()

        # Find the best matching original chunk
        best_idx = -1
        best_dist = float("inf")
        for i, chunk in enumerate(original_data["chunks"]):
            ts = chunk.get("timestamp", [0, 0])
            dist = abs(ts[0] - a_start)
            if dist < best_dist and dist < 2.0:  # within 2 seconds
                best_dist = dist
                best_idx = i

        if best_idx >= 0:
            chunk_words_map[best_idx].extend(aligned_seg.get("words", []))

    # Build the enriched output
    enriched_chunks = []
    for i, chunk in enumerate(original_data["chunks"]):
        enriched_chunk = dict(chunk)  # shallow copy
        words = chunk_words_map.get(i, [])
        if words:
            enriched_chunk["words"] = words
        else:
            enriched_chunk["words"] = []
        enriched_chunks.append(enriched_chunk)

    output = dict(original_data)
    output["chunks"] = enriched_chunks

    # Also add a flat word list at the top level
    output["word_segments"] = word_segments

    return output


def main():
    parser = argparse.ArgumentParser(
        description="Forced alignment on transcription JSON using whisperX"
    )
    parser.add_argument(
        "--json", required=True,
        help="Path to transcription JSON from transcribe.py",
    )
    parser.add_argument(
        "--audio", required=True,
        help="Path to original audio file (e.g. kap1.mp3)",
    )
    parser.add_argument(
        "--language", default="ru",
        help="Language code for alignment model (default: ru)",
    )
    parser.add_argument(
        "--align-model", default=None,
        help="Override alignment model name (e.g. a HuggingFace Wav2Vec2 model)",
    )
    parser.add_argument(
        "--device", default="auto",
        choices=["auto", "cpu", "cuda"],
        help="Device (default: auto = cuda if available else cpu)",
    )
    parser.add_argument(
        "--output", default=None,
        help="Output JSON path (default: <input_dir>/<base>-aligned.json)",
    )
    args = parser.parse_args()

    # ── Resolve paths ──────────────────────────────────────
    json_path = os.path.abspath(args.json)
    audio_path = os.path.abspath(args.audio)

    if not os.path.isfile(json_path):
        print(f"[✗] JSON file not found: {json_path}")
        sys.exit(1)
    if not os.path.isfile(audio_path):
        print(f"[✗] Audio file not found: {audio_path}")
        sys.exit(1)

    if args.output:
        output_path = os.path.abspath(args.output)
    else:
        base = os.path.splitext(os.path.basename(json_path))[0]
        out_dir = os.path.dirname(json_path)
        output_path = os.path.join(out_dir, f"{base}-aligned.json")

    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)

    # ── Device ─────────────────────────────────────────────
    if args.device == "auto":
        try:
            import torch
            device = "cuda" if torch.cuda.is_available() else "cpu"
        except ImportError:
            device = "cpu"
    else:
        device = args.device

    print(f"[*] Device:   {device}")
    print(f"[*] JSON:     {json_path}")
    print(f"[*] Audio:    {audio_path}")
    print(f"[*] Language: {args.language}")
    print(f"[*] Output:   {output_path}")
    print()

    # ── Load transcription ─────────────────────────────────
    print("[*] Loading transcription JSON ...", flush=True)

    # Detect JSONL format (each line is a separate JSON object)
    if json_path.endswith(".jsonl"):
        print(f"    Detected JSONL format", flush=True)
        data = load_jsonl(json_path)
    else:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)

    segments = segments_from_transcription(data)
    print(f"    {len(segments)} segments loaded", flush=True)

    # ── Load alignment model ───────────────────────────────
    model, metadata = load_alignment_model(
        language_code=args.language,
        device=device,
        model_name=args.align_model,
    )

    # ── Run alignment ──────────────────────────────────────
    aligned = run_alignment(segments, audio_path, model, metadata, device)

    # ── Merge results ──────────────────────────────────────
    print("[*] Merging alignment data into original JSON ...", flush=True)
    output_data = merge_alignment(data, aligned)

    # ── Write output ───────────────────────────────────────
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output_data, f, ensure_ascii=False, indent=2)
    print(f"  → {output_path}")

    # ── Summary ────────────────────────────────────────────
    total_words = len(output_data.get("word_segments", []))
    chunks_with_words = sum(1 for c in output_data["chunks"] if c.get("words"))
    print(f"\n[✓] Done — {total_words} words aligned across {chunks_with_words}/{len(output_data['chunks'])} chunks")


if __name__ == "__main__":
    main()
#!/usr/bin/env python3
"""
Forced alignment with ctc-forced-aligner (https://github.com/MahmoudAshraf97/ctc-forced-aligner).

Takes sentence-level timestamp JSON/JSONL input and runs forced alignment
via a Wav2Vec2 CTC model to produce word-level timestamps.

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
import math
import os
import sys
import time

import torch

os.environ.setdefault("HF_HUB_OFFLINE", "1")


def load_alignment_model(
    device: str,
    model_name: str | None = None,
    compute_dtype: torch.dtype = torch.float32,
    attn_implementation: str | None = None,
):
    """Load a Wav2Vec2 CTC forced-alignment model via ctc-forced-aligner.

    Args:
        device: Device string (e.g. "cuda", "cpu").
        model_name: HuggingFace model name or path. Defaults to
            MahmoudAshraf/mms-300m-1130-forced-aligner.
        compute_dtype: Torch dtype for model inference.
        attn_implementation: Attention implementation ("eager", "sdpa",
            "flash_attention_2", or None for auto).

    Returns:
        Tuple of (model, tokenizer).
    """
    from ctc_forced_aligner import load_alignment_model as _load_model

    if model_name is None:
        model_name = "MahmoudAshraf/mms-300m-1130-forced-aligner"

    print(f"[*] Loading alignment model ...", flush=True)
    print(f"    Model: {model_name}", flush=True)
    print(f"    Device: {device}", flush=True)
    print(f"    Compute dtype: {compute_dtype}", flush=True)

    model, tokenizer = _load_model(
        device=device,
        model_path=model_name,
        attn_implementation=attn_implementation,
        dtype=compute_dtype,
    )
    print(f"    Vocab size: {tokenizer.vocab_size}", flush=True)
    return model, tokenizer


def run_alignment(
    full_text: str,
    audio_path: str,
    model,
    tokenizer,
    device: str,
    language: str,
    romanize: bool = False,
    split_size: str = "word",
    batch_size: int = 4,
    window_size: int = 30,
    context_size: int = 2,
    compute_dtype: torch.dtype = torch.float32,
) -> list[dict]:
    """Run ctc-forced-aligner alignment on the full text.

    Args:
        full_text: Complete transcription text (all segments joined).
        audio_path: Path to the original audio file.
        model: Wav2Vec2 model from load_alignment_model().
        tokenizer: Tokenizer from load_alignment_model().
        device: Device string.
        language: ISO 639-3 language code (e.g. "rus", "eng").
        romanize: Enable romanization for non-latin scripts.
        split_size: Alignment granularity ("word", "sentence", "char").
        batch_size: Batch size for emission inference.
        window_size: Window size in seconds for audio chunking.
        context_size: Overlap between chunks in seconds.
        compute_dtype: Torch compute dtype.

    Returns:
        List of dicts with keys "start" (float), "end" (float),
        "text" (str), and "score" (float).
    """
    from ctc_forced_aligner import (
        generate_emissions,
        get_alignments,
        get_spans,
        load_audio,
        postprocess_results,
        preprocess_text,
    )

    print(f"[*] Preprocessing text ({split_size} split, romanize={romanize}) ...", flush=True)
    tokens_starred, text_starred = preprocess_text(
        full_text,
        romanize=romanize,
        language=language,
        split_size=split_size,
        star_frequency="segment",
    )
    print(f"    Tokens (starred): {len(tokens_starred)}", flush=True)

    print(f"[*] Loading audio ...", flush=True)
    audio_waveform = load_audio(audio_path, compute_dtype, device)
    print(f"    Duration: {audio_waveform.shape[0] / 16000:.1f}s", flush=True)

    print(f"[*] Generating emissions (window={window_size}s, context={context_size}s, batch={batch_size}) ...", flush=True)
    start = time.time()
    emissions, stride = generate_emissions(
        model, audio_waveform, window_size, context_size, batch_size
    )
    print(f"    Emissions shape: {emissions.shape}, stride: {stride}ms", flush=True)
    print(f"    Generated in {time.time() - start:.1f}s", flush=True)

    print(f"[*] Running CTC forced alignment ...", flush=True)
    start = time.time()
    segments, scores, blank_token = get_alignments(emissions, tokens_starred, tokenizer)
    print(f"    Segments: {len(segments)}", flush=True)
    print(f"    Aligned in {time.time() - start:.1f}s", flush=True)

    spans = get_spans(tokens_starred, segments, blank_token)
    print(f"    Spans: {len(spans)}", flush=True)

    results = postprocess_results(text_starred, spans, stride, scores, merge_threshold=0.0)
    n_words = len(results)
    print(f"[✓] Aligned {n_words} words", flush=True)

    # Convert summed log-prob scores to 0-1 confidence scores.
    # The score from postprocess_results is sum of log-probabilities
    # across all CTC frames for this word.  Normalise by word duration
    # to get per-frame average log-prob, then exponentiate.
    stride_sec = stride / 1000.0
    for r in results:
        dur = r["end"] - r["start"]
        n_frames = max(1, dur / stride_sec)
        avg_log_prob = r["score"] / n_frames
        # exp(avg_log_prob) gives a 0-1 confidence per frame
        r["score"] = math.exp(avg_log_prob)

    return results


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
    """Convert transcription JSON chunks to the internal segment format.

    Returns list of dicts with "start", "end", "text" keys.
    Also preserves original indices for later mapping.
    """
    segments = []
    for i, chunk in enumerate(data.get("chunks", [])):
        ts = chunk.get("timestamp", [None, None])
        text = chunk.get("text", "").strip()
        if ts[0] is not None and ts[1] is not None and text:
            segments.append({
                "index": i,
                "start": ts[0],
                "end": ts[1],
                "text": text,
            })
    return segments


def build_full_text(segments: list[dict]) -> str:
    """Join segment texts into a single transcription string."""
    return " ".join(seg["text"] for seg in segments)


def merge_alignment(original_data: dict, word_results: list[dict]) -> dict:
    """Merge word-level alignment results back into the original transcription JSON.

    Each word is assigned to the chunk whose timestamp range it falls within.
    Words that don't match any chunk are placed in an 'unmatched' list.

    Returns a new dict with the same top-level keys plus alignment info.
    """
    chunks = original_data.get("chunks", [])
    chunk_words_map: dict[int, list[dict]] = {i: [] for i in range(len(chunks))}
    unmatched_words = []

    for word in word_results:
        w_start = word["start"]
        w_end = word["end"]
        best_idx = -1
        best_overlap = -1.0

        for i, chunk in enumerate(chunks):
            ts = chunk.get("timestamp", [0, 0])
            c_start, c_end = ts[0], ts[1]

            # Calculate overlap fraction
            overlap_start = max(w_start, c_start)
            overlap_end = min(w_end, c_end)
            overlap = max(0.0, overlap_end - overlap_start)
            word_dur = w_end - w_start
            if word_dur > 0 and overlap / word_dur > best_overlap:
                best_overlap = overlap / word_dur
                best_idx = i

        entry = {
            "word": word["text"],
            "start": w_start,
            "end": w_end,
            "score": word.get("score", 0.0),
        }
        if best_idx >= 0 and best_overlap > 0.3:
            chunk_words_map[best_idx].append(entry)
        else:
            unmatched_words.append(entry)

    # Build enriched chunks
    enriched_chunks = []
    for i, chunk in enumerate(chunks):
        enriched_chunk = dict(chunk)
        words = chunk_words_map.get(i, [])
        enriched_chunk["words"] = words
        enriched_chunks.append(enriched_chunk)

    output = dict(original_data)
    output["chunks"] = enriched_chunks
    # Rename "text" → "word" to match the format demo.html expects
    output["word_segments"] = [
        {"word": w["text"], "start": w["start"], "end": w["end"], "score": w.get("score", 0.0)}
        for w in word_results
    ]
    if unmatched_words:
        output["unmatched_words"] = unmatched_words

    return output


def resolve_device(choice: str) -> str:
    """Resolve device string from user-friendly choice."""
    if choice == "auto":
        try:
            return "cuda" if torch.cuda.is_available() else "cpu"
        except Exception:
            return "cpu"
    return choice


def resolve_dtype(device: str, dtype_str: str) -> torch.dtype:
    """Resolve torch dtype from string name."""
    mapping = {
        "float16": torch.float16,
        "bfloat16": torch.bfloat16,
        "float32": torch.float32,
    }
    dtype = mapping.get(dtype_str, torch.float32)
    if dtype == torch.float16 and device == "cpu":
        print("    [i] float16 not supported on CPU, falling back to float32", flush=True)
        return torch.float32
    return dtype


def main():
    parser = argparse.ArgumentParser(
        description="Forced alignment on transcription JSON using ctc-forced-aligner"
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
        "--language", default="rus",
        help="Language code in ISO 639-3 format (default: rus)",
    )
    parser.add_argument(
        "--align-model", default=None,
        help="Override alignment model name (e.g. a HuggingFace Wav2Vec2 model). "
             "Defaults to MahmoudAshraf/mms-300m-1130-forced-aligner.",
    )
    parser.add_argument(
        "--device", default="auto",
        choices=["auto", "cpu", "cuda"],
        help="Device (default: auto = cuda if available else cpu)",
    )
    parser.add_argument(
        "--compute-dtype", default="float16",
        choices=["float16", "bfloat16", "float32"],
        help="Compute dtype for model inference (default: float16 on GPU, float32 on CPU)",
    )
    parser.add_argument(
        "--romanize", action="store_true", default=False,
        help="Enable romanization for non-latin scripts. Use if the model "
             "doesn't support your language's script.",
    )
    parser.add_argument(
        "--split-size", default="word",
        choices=["word", "sentence", "char"],
        help="Alignment granularity (default: word)",
    )
    parser.add_argument(
        "--batch-size", type=int, default=4,
        help="Batch size for emission inference (default: 4)",
    )
    parser.add_argument(
        "--window-size", type=int, default=30,
        help="Window size in seconds for audio chunking (default: 30)",
    )
    parser.add_argument(
        "--context-size", type=int, default=2,
        help="Overlap between audio chunks in seconds (default: 2)",
    )
    parser.add_argument(
        "--attn-implementation", default=None,
        choices=["eager", "sdpa", "flash_attention_2", None],
        help="Attention implementation (default: auto)",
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

    # ── Device & dtype ─────────────────────────────────────
    device = resolve_device(args.device)
    compute_dtype = resolve_dtype(device, args.compute_dtype)

    print(f"[*] Device:   {device}")
    print(f"[*] Dtype:    {compute_dtype}")
    print(f"[*] JSON:     {json_path}")
    print(f"[*] Audio:    {audio_path}")
    print(f"[*] Language: {args.language}")
    print(f"[*] Output:   {output_path}")
    print()

    # ── Load transcription ─────────────────────────────────
    print("[*] Loading transcription JSON ...", flush=True)

    if json_path.endswith(".jsonl"):
        print("    Detected JSONL format", flush=True)
        data = load_jsonl(json_path)
    else:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)

    segments = segments_from_transcription(data)
    print(f"    {len(segments)} segments loaded", flush=True)

    # ── Build full text ────────────────────────────────────
    full_text = build_full_text(segments)
    print(f"    Full text length: {len(full_text)} chars", flush=True)

    # ── Load alignment model ───────────────────────────────
    model, tokenizer = load_alignment_model(
        device=device,
        model_name=args.align_model,
        compute_dtype=compute_dtype,
        attn_implementation=args.attn_implementation,
    )

    # ── Run alignment ──────────────────────────────────────
    word_results = run_alignment(
        full_text=full_text,
        audio_path=audio_path,
        model=model,
        tokenizer=tokenizer,
        device=device,
        language=args.language,
        romanize=args.romanize,
        split_size=args.split_size,
        batch_size=args.batch_size,
        window_size=args.window_size,
        context_size=args.context_size,
        compute_dtype=compute_dtype,
    )

    # ── Merge results ──────────────────────────────────────
    print("[*] Merging alignment data into original JSON ...", flush=True)
    output_data = merge_alignment(data, word_results)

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
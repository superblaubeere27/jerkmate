#!/usr/bin/env python3
"""
Transcribe an audio file using OpenAI Whisper from Hugging Face.

Produces: .txt (timestamps), .srt, .vtt, .json.

Usage:
  python3 transcribe.py --audio kap1.mp3
  python3 transcribe.py --audio kap1.mp3 --language ru
"""

import argparse
import json
import os
import sys
import time

# ── Prevent any network requests ─────────────────────────────
# The model is already cached. If it's not, the script fails
# fast with a clear error instead of hanging on a download.
os.environ.setdefault("HF_HUB_OFFLINE", "1")


def transcribe(
    audio_path: str,
    model_id: str,
    device: str = "cpu",
    language: str | None = None,
) -> dict:
    """Run whisper pipeline and return the raw result dict."""
    import torch
    from transformers import (
        AutoModelForSpeechSeq2Seq,
        AutoProcessor,
        pipeline,
    )

    dtype = torch.float16 if device == "cuda" else torch.float32

    # ── Load processor ──────────────────────────────────────
    print(f"[*] Loading processor for {model_id} ...", flush=True)
    processor = AutoProcessor.from_pretrained(model_id, local_files_only=True)

    # ── Load model ──────────────────────────────────────────
    print(f"[*] Loading model on {device} ...", flush=True)
    model = AutoModelForSpeechSeq2Seq.from_pretrained(
        model_id,
        local_files_only=True,
        torch_dtype=dtype,
        low_cpu_mem_usage=True,
        use_safetensors=True,
    )
    model.to(device)
    model.eval()

    # ── Create pipeline ─────────────────────────────────────
    print("[*] Creating ASR pipeline ...", flush=True)
    pipe_device = 0 if device == "cuda" else -1
    pipe = pipeline(
        "automatic-speech-recognition",
        model=model,
        tokenizer=processor.tokenizer,
        feature_extractor=processor.feature_extractor,
        device=pipe_device,
    )

    # ── Generate kwargs ─────────────────────────────────────
    generate_kwargs = {}
    if language:
        generate_kwargs["language"] = language

    # ── Transcribe ──────────────────────────────────────────
    print(f"[*] Transcribing {os.path.basename(audio_path)} ...", flush=True)
    start = time.time()

    result = pipe(
        audio_path,
        generate_kwargs=generate_kwargs,
        return_timestamps=True,
        chunk_length_s=30,
        batch_size=8 if device == "cuda" else 16,
    )

    elapsed = time.time() - start
    dur = result.get("duration") or 0
    if dur > 0:
        rt = elapsed / dur
        print(f"[✓] Transcribed {dur:.1f}s audio in {elapsed:.1f}s (RT={rt:.2f}x)")
    else:
        print(f"[✓] Transcribed in {elapsed:.1f}s")
    return result


# ── Timestamp helpers ────────────────────────────────────────

def _fmt_ts(seconds: float) -> str:
    """HH:MM:SS.mmm"""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int(round((seconds - int(seconds)) * 1000))
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


# ── Output writers ───────────────────────────────────────────

def write_txt(result: dict, path: str):
    with open(path, "w", encoding="utf-8") as f:
        for chunk in result.get("chunks", []):
            ts = chunk.get("timestamp", (None, None))
            text = chunk.get("text", "").strip()
            if ts[0] is not None and text:
                f.write(f"[{_fmt_ts(ts[0])}] {text}\n")
    print(f"  → {path}")


def write_srt(result: dict, path: str):
    with open(path, "w", encoding="utf-8") as f:
        for i, chunk in enumerate(result.get("chunks", []), 1):
            ts = chunk.get("timestamp", (None, None))
            text = chunk.get("text", "").strip()
            if ts[0] is not None and ts[1] is not None and text:
                f.write(f"{i}\n")
                f.write(f"{_fmt_ts(ts[0])} --> {_fmt_ts(ts[1])}\n")
                f.write(f"{text}\n\n")
    print(f"  → {path}")


def write_vtt(result: dict, path: str):
    with open(path, "w", encoding="utf-8") as f:
        f.write("WEBVTT\n\n")
        for chunk in result.get("chunks", []):
            ts = chunk.get("timestamp", (None, None))
            text = chunk.get("text", "").strip()
            if ts[0] is not None and ts[1] is not None and text:
                start = _fmt_ts(ts[0]).replace(",", ".")
                end = _fmt_ts(ts[1]).replace(",", ".")
                f.write(f"{start} --> {end}\n{text}\n\n")
    print(f"  → {path}")


# ── CLI ──────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Transcribe audio with Whisper from Hugging Face"
    )
    parser.add_argument(
        "--audio", required=True, help="Path to audio file (e.g. kap1.mp3)"
    )
    parser.add_argument(
        "--model",
        default="openai/whisper-large-v3-turbo",
        help="Hugging Face model ID",
    )
    parser.add_argument(
        "--output-dir",
        default="./output",
        help="Output directory (default: ./output)",
    )
    parser.add_argument(
        "--language",
        default=None,
        help="Force language code (e.g. 'en', 'ru'). Auto-detect if omitted.",
    )
    parser.add_argument(
        "--device",
        default="auto",
        choices=["auto", "cpu", "cuda"],
        help="Device (default: auto = cuda if available else cpu)",
    )
    args = parser.parse_args()

    # ── Paths ───────────────────────────────────────────────
    audio_path = os.path.abspath(args.audio)
    output_dir = os.path.abspath(args.output_dir)
    os.makedirs(output_dir, exist_ok=True)

    if not os.path.isfile(audio_path):
        print(f"[✗] Audio file not found: {audio_path}")
        sys.exit(1)

    # ── Device ──────────────────────────────────────────────
    if args.device == "auto":
        try:
            import torch
            device = "cuda" if torch.cuda.is_available() else "cpu"
        except ImportError:
            device = "cpu"
    else:
        device = args.device

    print(f"[*] Device:  {device}")
    print(f"[*] Input:   {audio_path}")
    print(f"[*] Model:   {args.model}")
    print(f"[*] Output:  {output_dir}/")
    print()

    # ── Transcribe ──────────────────────────────────────────
    try:
        result = transcribe(audio_path, args.model, device, args.language)
    except Exception as e:
        print(f"\n[✗] Transcription failed: {e}")
        # If the model isn't cached, give clear instructions
        if "offline" in str(e).lower() or "local_files_only" in str(e).lower():
            print()
            print("    The model is not cached yet. To download it first, run:")
            print(f"      HF_HUB_OFFLINE=0 python3 -c \"from transformers import AutoProcessor, AutoModelForSpeechSeq2Seq; AutoProcessor.from_pretrained('{args.model}'); AutoModelForSpeechSeq2Seq.from_pretrained('{args.model}', use_safetensors=True)\"")
        sys.exit(1)

    # ── Write outputs ───────────────────────────────────────
    base = os.path.splitext(os.path.basename(audio_path))[0]

    write_txt(result, os.path.join(output_dir, f"{base}.txt"))
    write_srt(result, os.path.join(output_dir, f"{base}.srt"))
    write_vtt(result, os.path.join(output_dir, f"{base}.vtt"))

    json_path = os.path.join(output_dir, f"{base}.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"  → {json_path}")

    print(f"\n[✓] Done — all outputs in {output_dir}/")


if __name__ == "__main__":
    main()
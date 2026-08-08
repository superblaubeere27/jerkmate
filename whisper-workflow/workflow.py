#!/usr/bin/env python3
"""
workflow.py — single entry point for the entire whisper → LLM → alignment pipeline.

The pipeline is split into four subcommands:

  pre-llm   : everything before the LLM enrichment
              (whisper transcription + chunk grouping).
              Produces 01_transcribe.json and 02_groups.jsonl.
  llm       : the LLM enrichment step (resumable / interruptable).
              Produces 03_enriched.jsonl. Use --limit to cap how many
              LLM requests are sent in one run.
  align     : the forced-alignment step (word-level timings).
              Produces 05_aligned.json from 04_aligned.jsonl.
  post-llm  : everything after the LLM enrichment except forced alignment
              (timestamp alignment + word-level timing enrichment).
              Produces 06_final.json and packages it into a ZIP.
              Requires 'align' to have been run (for 05_aligned.json).

Output organisation
-------------------
All artifacts for a job live under a per-job directory:

  <output-dir>/<base>/
    01_transcribe.json   whisper chunks with timestamps
    02_groups.jsonl      chunk groups (input to the LLM step)
    03_enriched.jsonl    LLM-enriched groups
    04_aligned.jsonl     LLM sentences aligned to chunk timestamps
    05_aligned.json      forced-alignment word-level timings
    06_final.json        final enriched-with-timing result

  <output-dir>/<zip-name>.zip   ZIP package: final JSON + a copy of the audio

where <base> is derived from the audio filename (e.g. kap1.mp3 -> kap1), and
<zip-name> defaults to 007_enriched_with_timing.zip. The ZIP is written
directly under <output-dir> and contains exactly two files: the final JSON
(06_final.json, renamed via --json-name) and a copy of the source audio
(renamed via --audio-name). Those names matter for the frontend, so they can
be chosen from the CLI.

Examples
--------
  # 1) Everything up to the LLM step
  ./run-in-env.sh python workflow.py pre-llm --audio kap1.mp3 --device cuda

  # 2) Enrich with the LLM — resume-safe, cap this run to 50 requests
  ./run-in-env.sh python workflow.py llm --limit 50

  # 3) Timestamp alignment + word-level timing enrichment -> ZIP
  #    (run 'align' first if 05_aligned.json does not exist yet)
  #    Names of the ZIP, audio and JSON inside it are chosen for the frontend.
  ./run-in-env.sh python workflow.py post-llm --audio kap1.mp3 --device cuda \
        --zip-name 007_enriched_with_timing.zip \
        --audio-name kap1.mp3 --json-name final.json

  # 4) Forced alignment (word-level timings) — its own step
  ./run-in-env.sh python workflow.py align --audio kap1.mp3 --device cuda

Note: the 'align' step romanizes the text for forced alignment by default
(--no-romanize to disable). This is required because the mms aligner's
tokenizer is Latin-only; Cyrillic input must be romanized to be tokenized.
Romanization is internal only — the output keeps the original Cyrillic text.
"""

import argparse
import json
import math
import os
import re
import sys
import time
import zipfile
from difflib import SequenceMatcher
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, Field, TypeAdapter, model_validator

# ─────────────────────────────────────────────────────────────────────────────
# Paths & config
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_OUTPUT_DIR = Path("./output")

# Stage file names (in a per-job directory)
STAGE_TRANSCRIBE = "01_transcribe.json"
STAGE_GROUPS = "02_groups.jsonl"
STAGE_ENRICHED = "03_enriched.jsonl"
STAGE_ALIGNED_JSONL = "04_aligned.jsonl"
STAGE_ALIGNED_JSON = "05_aligned.json"
STAGE_FINAL = "06_final.json"

SYSTEM_PROMPT_FILE = Path("system-prompt.txt")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
LLM_RETRIES = 5
LLM_RETRY_DELAY_SEC = 5
GROUP_MIN_WORDS = 30
GROUP_MAX_WORDS = 80


def job_dir(output_dir: Path, base: str) -> Path:
    return output_dir / base


def resolve_job_dir(output_dir: Path, base: Optional[str]) -> Path:
    """Return the job directory for a run.

    If *base* is given, use output_dir/<base>. Otherwise auto-detect a job
    subdirectory under output_dir that already contains a groups file
    (i.e. a pre-llm run). If several match, ask the user to pick with --base.
    """
    if base:
        return job_dir(output_dir, base)
    candidates = sorted(
        p for p in output_dir.iterdir()
        if p.is_dir() and (p / STAGE_GROUPS).exists()
    ) if output_dir.is_dir() else []
    if not candidates:
        print(f"[i] No job directory with a '{STAGE_GROUPS}' file found under {output_dir}.",
              file=sys.stderr)
        print(f"    Run 'pre-llm --audio <file>' first, or pass --base <name>.", file=sys.stderr)
        sys.exit(1)
    if len(candidates) > 1:
        print(f"[i] Multiple job directories found under {output_dir}:", file=sys.stderr)
        for c in candidates:
            print(f"    - {c.name}", file=sys.stderr)
        print(f"    Pass --base <name> to choose one.", file=sys.stderr)
        sys.exit(1)
    return candidates[0]


def base_from_audio(audio_path: str) -> str:
    return Path(audio_path).stem


# ─────────────────────────────────────────────────────────────────────────────
# Phase 1 — pre-llm: transcription
# ─────────────────────────────────────────────────────────────────────────────

def transcribe_audio(
    audio_path: str,
    model_id: str,
    device: str = "cpu",
    language: Optional[str] = None,
) -> dict:
    """Run whisper pipeline and return the raw result dict."""
    import torch
    from transformers import (
        AutoModelForSpeechSeq2Seq,
        AutoProcessor,
        pipeline,
    )

    dtype = torch.float16 if device == "cuda" else torch.float32

    print(f"[*] Loading processor for {model_id} ...", flush=True)
    processor = AutoProcessor.from_pretrained(model_id, local_files_only=True)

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

    print("[*] Creating ASR pipeline ...", flush=True)
    pipe_device = 0 if device == "cuda" else -1
    pipe = pipeline(
        "automatic-speech-recognition",
        model=model,
        tokenizer=processor.tokenizer,
        feature_extractor=processor.feature_extractor,
        device=pipe_device,
    )

    generate_kwargs = {}
    if language:
        generate_kwargs["language"] = language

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
        print(f"[✓] Transcribed {dur:.1f}s audio in {elapsed:.1f}s (RT={elapsed / dur:.2f}x)")
    else:
        print(f"[✓] Transcribed in {elapsed:.1f}s")
    return result


# ─────────────────────────────────────────────────────────────────────────────
# Phase 1 — pre-llm: chunk grouping
# ─────────────────────────────────────────────────────────────────────────────

def chunks_into_groups(chunks, min_words: int, max_words: int):
    """Group chunks. Finalize when sentence ends (period) with >= min_words,
    OR immediately when word_count >= max_words."""
    groups = []
    current = []
    for chunk in chunks:
        current.append(chunk)
        text = chunk.get("text", "")
        word_count = sum(len(c["text"].split()) for c in current)
        if word_count >= max_words:
            groups.append(current)
            current = []
        elif text.rstrip().endswith(".") and word_count >= min_words:
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    return groups


def group_to_record(group):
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


def print_group_statistics(groups):
    word_counts = [g["word_count"] for g in groups]
    if not word_counts:
        print("No groups found.")
        return
    print(f"\n  Groups: {len(groups)}  |  Min: {min(word_counts)}  |  "
          f"Max: {max(word_counts)}  |  Avg: {sum(word_counts) / len(word_counts):.1f} words")


def run_pre_llm(args) -> None:
    """Transcribe + chunk grouping → 01_transcribe.json and 02_groups.jsonl."""
    audio_path = os.path.abspath(args.audio)
    if not os.path.isfile(audio_path):
        print(f"[✗] Audio file not found: {audio_path}", file=sys.stderr)
        sys.exit(1)

    output_dir = Path(args.output_dir).expanduser().resolve()
    base = base_from_audio(audio_path)
    jdir = job_dir(output_dir, base)
    jdir.mkdir(parents=True, exist_ok=True)

    # --- Device resolution ---
    device = args.device
    if device == "auto":
        try:
            import torch
            device = "cuda" if torch.cuda.is_available() else "cpu"
        except ImportError:
            device = "cpu"

    print(f"[*] Device: {device}")
    print(f"[*] Output dir: {jdir}")

    # --- 1. Transcribe ---
    transcribe_path = jdir / STAGE_TRANSCRIBE
    if transcribe_path.exists() and not args.force:
        print(f"[i] Using existing transcription: {transcribe_path}")
        with open(transcribe_path, encoding="utf-8") as f:
            result = json.load(f)
    else:
        result = transcribe_audio(audio_path, args.model, device, args.language)
        with open(transcribe_path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f"  → {transcribe_path}")

    # --- 2. Chunk grouping ---
    chunks = result.get("chunks", [])
    if not chunks:
        print(f"[✗] No chunks found in transcription: {transcribe_path}", file=sys.stderr)
        sys.exit(1)
    print(f"[*] Read {len(chunks)} chunks from {transcribe_path}")

    groups = chunks_into_groups(chunks, GROUP_MIN_WORDS, GROUP_MAX_WORDS)
    records = [group_to_record(g) for g in groups]

    groups_path = jdir / STAGE_GROUPS
    with open(groups_path, "w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"  → {groups_path}")

    print_group_statistics(records)
    print(f"\n[✓] pre-llm done. Next: run the 'llm' subcommand.")


# ─────────────────────────────────────────────────────────────────────────────
# Phase 2 — llm: LLM enrichment (resumable)
# ─────────────────────────────────────────────────────────────────────────────

class SentencePart(BaseModel):
    """A single word or short idiom from the corrected sentence."""
    phrase: str = Field(
        description="Word or short idiom (MUST match substring in 'sentence' exactly)."
    )
    translation: str = Field(description="Deutsche Übersetzung in diesem Kontext.")
    role: str = Field(
        description="Grammatical analysis using concise abbreviations "
                    "(e.g., 'Gen. Sg. f.', 'Perf. 3rd Sg.')."
    )
    lemma: Optional[str] = Field(
        default=None,
        description="Include if the word is inflected/declined and the lemma differs from phrase. "
                    "Omit if the word is already in its lemma form.",
    )
    lemTrans: Optional[str] = Field(
        default=None,
        description="Deutsche Übersetzung des Lemmas. Required when lemma is present.",
    )
    context: Optional[str] = Field(
        default=None,
        description="Deutsche Erklärung zu Idiomen, Partikeln oder Bedeutungsnuancen. "
                    "NIEMALS ASR-Fehler erklären! Omit entirely for straightforward literal words.",
    )

    @model_validator(mode="after")
    def check_lemTrans_with_lemma(self):
        if self.lemma is not None and self.lemTrans is None:
            raise ValueError(
                f"lemTrans is required when lemma is present. "
                f"phrase={self.phrase!r}, lemma={self.lemma!r}"
            )
        return self


class Sentence(BaseModel):
    """A single corrected Russian sentence with translation and grammatical breakdown."""
    sentence: str = Field(description="Corrected and punctuated Russian sentence.")
    translation: str = Field(description="Deutsche Übersetzung des ganzen Satzes.")
    parts: List[SentencePart] = Field(description="Grammatical breakdown of every word/idiom.")


SentenceArray = TypeAdapter(List[Sentence])


def sentence_array_schema() -> dict:
    """Build a plain JSON Schema for an array of Sentence objects."""
    s = Sentence.model_json_schema()
    defs = s.get("$defs", {})
    sentence_def = {k: v for k, v in s.items() if k != "$defs"}
    defs["Sentence"] = sentence_def
    sp_schema = defs.get("SentencePart", {})
    req = sp_schema.setdefault("required", [])
    for field in ("lemTrans", "lemma"):
        if field not in req:
            req.append(field)
    return {
        "type": "array",
        "items": {"$ref": "#/$defs/Sentence"},
        "$defs": defs,
    }


def load_system_prompt(path: Path) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read().strip()


def load_input_lines(path: Path) -> list:
    with open(path, encoding="utf-8") as f:
        return [line.rstrip("\n") for line in f if line.strip()]


def count_existing_output(path: Path) -> int:
    """Count non-empty lines already written to the output file."""
    if not path.exists():
        return 0
    count = 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                count += 1
    return count


def call_gemini_structured(client, system_prompt_text: str, user_text: str, model: str) -> str:
    """Send user_text to Gemini with system prompt + Pydantic schema."""
    interaction = client.interactions.create(
        model=model,
        input=user_text,
        system_instruction=system_prompt_text,
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": sentence_array_schema(),
        },
    )
    return interaction.output_text


def build_output_record(input_line: str, llm_text: str, model: str, validated: bool = False) -> dict:
    """Combine the original JSON line with LLM result."""
    input_obj = json.loads(input_line)
    record = {"input": input_obj, "llm": {"model": model}}
    if validated:
        record["llm"]["output"] = json.loads(llm_text)
    else:
        record["llm"]["raw_text"] = llm_text
    return record


def run_llm(args) -> None:
    """Enrich groups with the LLM → 03_enriched.jsonl (resumable)."""
    from google import genai

    api_key = os.environ.get("GEMINI_API_KEY", "")
    if not api_key:
        print("ERROR: GEMINI_API_KEY environment variable is not set.", file=sys.stderr)
        sys.exit(1)

    output_dir = Path(args.output_dir).expanduser().resolve()
    jdir = resolve_job_dir(output_dir, args.base)
    jdir.mkdir(parents=True, exist_ok=True)

    input_path = jdir / STAGE_GROUPS
    output_path = jdir / STAGE_ENRICHED

    if not SYSTEM_PROMPT_FILE.exists():
        print(f"ERROR: System prompt file not found: {SYSTEM_PROMPT_FILE}", file=sys.stderr)
        sys.exit(1)
    system_prompt_text = load_system_prompt(SYSTEM_PROMPT_FILE)

    if not input_path.exists():
        print(f"ERROR: Input file not found: {input_path} (run 'pre-llm' first)", file=sys.stderr)
        sys.exit(1)
    input_lines = load_input_lines(input_path)
    total = len(input_lines)
    print(f"Loaded {total} lines from {input_path}")

    # --- Determine resume point ---
    start_index = count_existing_output(output_path)
    if start_index > 0:
        print(f"Resuming from line {start_index}/{total} (already processed)")
    elif output_path.exists():
        print("Output file exists but is empty — starting from the beginning")
    else:
        print("Starting from the beginning")

    # --- Apply --limit (how many NEW requests this run) ---
    end_index = total
    if args.limit is not None:
        end_index = min(total, start_index + args.limit)
        print(f"  --limit {args.limit}: will send at most {args.limit} new request(s) "
              f"(lines {start_index}..{end_index})")

    if start_index >= end_index:
        print("Nothing to do — all requested lines are already processed.")
        return

    model = args.model or GEMINI_MODEL
    retries = args.retries or LLM_RETRIES
    client = genai.Client(api_key=api_key)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if start_index > 0 else "w"
    with open(output_path, mode, encoding="utf-8") as out_f:
        for i in range(start_index, end_index):
            line = input_lines[i]
            text_obj = json.loads(line)
            user_text = text_obj.get("text", "")

            if not user_text.strip():
                print(f"  [{i+1}/{total}] SKIP (empty text)")
                record = build_output_record(line, "", model)
                out_f.write(json.dumps(record, ensure_ascii=False) + "\n")
                out_f.flush()
                continue

            last_error = None
            validated = False
            llm_text = ""

            for attempt in range(1, retries + 1):
                try:
                    llm_text = call_gemini_structured(client, system_prompt_text, user_text, model)
                    SentenceArray.validate_json(llm_text)
                    validated = True
                    last_error = None
                    break
                except Exception as exc:
                    last_error = exc
                    print(f"  [{i+1}/{total}] Attempt {attempt}/{retries} failed: {exc}", flush=True)
                    if attempt < retries:
                        time.sleep(LLM_RETRY_DELAY_SEC * attempt)

            word_count = len(user_text.split())
            preview = user_text[:80].replace("\n", " ")
            status = "OK" if validated else "PARSE_ERROR" if last_error else "ERROR"
            print(f"  [{i+1}/{total}] {status} ({word_count:3d} words) {preview}…")

            if not llm_text:
                llm_text = f"__LLM_ERROR__: {last_error}"

            record = build_output_record(line, llm_text, model, validated=validated)
            if validated:
                for sent in record["llm"]["output"]:
                    for part in sent["parts"]:
                        if part.get("lemma") is None:
                            del part["lemma"]
                        if part.get("lemTrans") is None:
                            del part["lemTrans"]
            out_f.write(json.dumps(record, ensure_ascii=False) + "\n")
            out_f.flush()

    print(f"\nDone. Enriched JSONL written to {output_path}")
    if end_index < total:
        print(f"  {total - end_index} line(s) remain. Re-run 'llm' to continue.")


# ─────────────────────────────────────────────────────────────────────────────
# Phase 3 — post-llm: timestamp alignment (006)
# ─────────────────────────────────────────────────────────────────────────────

def extract_words(text: str):
    """Return list of (word_text, char_start, char_end) for each whitespace token."""
    words = []
    for m in re.finditer(r"\S+", text):
        words.append((m.group(), m.start(), m.end()))
    return words


def get_chunk_for_char(char_pos: int, chunks_with_ranges):
    for ci in chunks_with_ranges:
        if ci["char_start"] <= char_pos < ci["char_end"]:
            return ci
    return chunks_with_ranges[-1]


_LATIN_TO_CYRILLIC = str.maketrans({
    "a": "а", "e": "е", "o": "о", "c": "с", "p": "р", "x": "х", "y": "у", "l": "л",
    "A": "А", "E": "Е", "O": "О", "C": "С", "P": "Р", "X": "Х", "Y": "У", "L": "Л",
})


def _normalize(text: str) -> str:
    return text.lower().translate(_LATIN_TO_CYRILLIC)


def find_phrase_in_text_case_insensitive(phrase, text, start_pos=0):
    text_norm = _normalize(text)
    phrase_norm = _normalize(phrase)
    idx = text_norm.find(phrase_norm, start_pos)
    if idx >= 0:
        return (idx, idx + len(phrase))
    return None


def align_words_to_words(input_words, llm_words):
    input_norm = [w[0].lower() for w in input_words]
    llm_norm = [w[0].lower() for w in llm_words]
    matcher = SequenceMatcher(None, input_norm, llm_norm)
    mapping = {}
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(j2 - j1):
                mapping[j1 + k] = i1 + k
    return mapping


def align_timestamps_process_line(data: dict) -> list:
    input_data = data["input"]
    llm_data = data["llm"]
    chunks = input_data["chunks"]
    sentences = llm_data["output"]

    full_input = ""
    chunks_with_ranges = []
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

    full_llm = ""
    sentence_ranges = []
    for s in sentences:
        sep = " " if full_llm else ""
        s_start = len(full_llm) + len(sep)
        full_llm += sep + s["sentence"]
        s_end = len(full_llm)
        sentence_ranges.append((s_start, s_end))
    llm_words = extract_words(full_llm)

    word_mapping = align_words_to_words(input_words, llm_words)

    sentence_assignments = []
    for s_idx, s in enumerate(sentences):
        s_start, s_end = sentence_ranges[s_idx]
        llm_indices = [
            wi for wi, (_, ws, we) in enumerate(llm_words)
            if ws >= s_start and we <= s_end
        ]
        input_indices = []
        for li in llm_indices:
            if li in word_mapping:
                input_indices.append(word_mapping[li])

        timestamp = None
        if input_indices:
            first_inp = input_words[min(input_indices)]
            last_inp = input_words[max(input_indices)]
            first_chunk = get_chunk_for_char(first_inp[1], chunks_with_ranges)
            last_chunk = get_chunk_for_char(last_inp[2] - 1, chunks_with_ranges)
            timestamp = [first_chunk["timestamp"][0], last_chunk["timestamp"][1]]
        else:
            s_clean = re.sub(r"[^\w\s]", "", s["sentence"]).strip().lower()
            inp_clean = re.sub(r"[^\w\s]", "", full_input).strip().lower()
            pos = inp_clean.find(s_clean)
            if pos >= 0 and inp_clean:
                ratio = pos / max(len(inp_clean), 1)
                approx_char = int(ratio * max(len(full_input), 1))
                end_ratio = (pos + len(s_clean)) / max(len(inp_clean), 1)
                approx_end_char = int(end_ratio * max(len(full_input), 1))
                fch = get_chunk_for_char(min(approx_char, len(full_input) - 1), chunks_with_ranges)
                ech = get_chunk_for_char(min(approx_end_char, len(full_input) - 1), chunks_with_ranges)
                timestamp = [fch["timestamp"][0], ech["timestamp"][1]]
            else:
                timestamp = [chunks[0]["timestamp"][0], chunks[-1]["timestamp"][1]]

        sentence_assignments.append({
            "sentence": s["sentence"],
            "translation": s["translation"],
            "parts": s["parts"],
            "timestamp": timestamp,
        })

    groups = {}
    for sa in sentence_assignments:
        key = (sa["timestamp"][0], sa["timestamp"][1])
        groups.setdefault(key, []).append(sa)

    results = []
    for ts_key, sas in groups.items():
        if len(sas) == 1:
            sentence_text = sas[0]["sentence"]
            translation_text = sas[0]["translation"]
            parts_list = sas[0]["parts"]
        else:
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

        aligned_parts = []
        pass1_results = []
        search_pos = 0
        claimed_ranges = []

        def _range_overlaps(start, end, claimed):
            return any(not (end <= cs or start >= ce) for cs, ce in claimed)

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
                pos = r[1]
            pass1_results.append(result)
            if result is not None:
                claimed_ranges.append(result)
                claimed_ranges.sort()
                search_pos = result[1]

        for i, part in enumerate(parts_list):
            if pass1_results[i] is not None:
                continue
            phrase = part["phrase"]
            r = find_phrase_in_text_case_insensitive(phrase, sentence_text, 0)
            if r is not None:
                pass1_results[i] = r
                claimed_ranges.append(r)
                claimed_ranges.sort()

        for i, part in enumerate(parts_list):
            result = pass1_results[i]
            aligned = {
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


def run_align_timestamps(enriched_path: Path, out_path: Path) -> None:
    """006 → LLM sentences aligned to chunk timestamps."""
    with open(enriched_path, encoding="utf-8") as f:
        lines = [ln.strip() for ln in f if ln.strip()]
    all_results = []
    skipped = 0
    for line in lines:
        data = json.loads(line)
        if "output" not in data.get("llm", {}):
            skipped += 1  # LLM error line — no parsed output to align
            continue
        all_results.extend(align_timestamps_process_line(data))
    if skipped:
        print(f"  (skipped {skipped} line(s) with no LLM output — re-run 'llm' to fix)")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        for entry in all_results:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    print(f"  Processed {len(lines)} input lines → {len(all_results)} output entries")
    print(f"  → {out_path}")


# ─────────────────────────────────────────────────────────────────────────────
# Phase 3 — post-llm: forced alignment (align.py)
# ─────────────────────────────────────────────────────────────────────────────

def load_alignment_model(device, model_name=None):
    from ctc_forced_aligner import load_alignment_model as _load_model

    if model_name is None:
        model_name = "MahmoudAshraf/mms-300m-1130-forced-aligner"
    print(f"[*] Loading alignment model ({model_name}) on {device} ...", flush=True)
    model, tokenizer = _load_model(
        device=device,
        model_path=model_name,
        attn_implementation=None,
        dtype=torch.float32,
    )
    return model, tokenizer


def run_alignment(segments, audio_path, model, tokenizer, device, language, romanize,
                  window_sec=60.0, margin_sec=0.5):
    """Word-level forced alignment, processed in independent time windows.

    Aligning a long file (e.g. 30+ min) as one single CTC pass can collapse a
    whole trailing region into blanks: the MMS-300m aligner drifts / loses sync
    and emits no words for minutes at a time (observed here as a ~5.6 min gap
    near the end of kap1, leaving every sentence in that span unmapped).  By
    splitting the audio + text into short windows and aligning each window
    independently we avoid that failure mode and get word timings across the
    whole file.
    """
    from ctc_forced_aligner import (
        generate_emissions,
        get_alignments,
        get_spans,
        load_audio,
        postprocess_results,
        preprocess_text,
    )
    from ctc_forced_aligner.alignment_utils import SAMPLING_FREQ

    # Sort by start time (defensive) and group segments into windows of at most
    # ``window_sec``. Each window's text is the concatenation of its segments,
    # and its audio is the slice covering that span (plus a small margin).
    ordered = sorted(segments, key=lambda s: s.get("start", 0.0))
    windows = []
    cur = []
    win_start = None
    win_end = None
    for seg in ordered:
        s = seg.get("start", 0.0)
        e = seg.get("end", s)
        if cur and (e - win_start) > window_sec:
            windows.append((win_start, win_end, cur))
            cur, win_start, win_end = [], None, None
        if win_start is None:
            win_start = s
        win_end = e
        cur.append(seg)
    if cur:
        windows.append((win_start, win_end, cur))

    print(f"[*] Loading audio ...", flush=True)
    audio_waveform = load_audio(audio_path, torch.float32, device)
    total_sec = audio_waveform.size(0) / float(SAMPLING_FREQ)

    all_results = []
    total_expected = 0   # words in the source text, across all windows
    total_aligned = 0    # words that landed inside a window's core span
    for wi, (w_start, w_end, win_segs) in enumerate(windows):
        text = " ".join(seg.get("text", "").strip() for seg in win_segs).strip()
        if not text:
            continue
        # Slice bounds (seconds), padded on both sides, clamped to the file.
        lo = max(0.0, w_start - margin_sec)
        hi = min(total_sec, w_end + margin_sec)
        if hi <= lo:
            continue
        s0 = int(lo * SAMPLING_FREQ)
        s1 = int(hi * SAMPLING_FREQ)
        window_waveform = audio_waveform[s0:s1]

        print(f"[*] Window {wi+1}/{len(windows)}: {lo:.2f}s–{hi:.2f}s "
              f"({len(win_segs)} segs) ...", flush=True)

        tokens_starred, text_starred = preprocess_text(
            text, romanize=romanize, language=language,
            split_size="word", star_frequency="segment",
        )
        if not tokens_starred:
            continue

        emissions, stride = generate_emissions(model, window_waveform, 30, 2, 4)
        aln_segments, scores, blank_token = get_alignments(
            emissions, tokens_starred, tokenizer)
        spans = get_spans(tokens_starred, aln_segments, blank_token)
        results = postprocess_results(
            text_starred, spans, stride, scores, merge_threshold=0.0)

        stride_sec = stride / 1000.0
        rel_start = w_start - lo   # core window start, relative to this slice
        rel_end = w_end - lo       # core window end, relative to this slice
        # ``results`` has one entry per source word (postprocess_results skips
        # the <star> markers), so its length is this window's expected count.
        window_expected = len(results)
        total_expected += window_expected
        window_aligned = 0
        for r in results:
            dur = r["end"] - r["start"]
            n_frames = max(1, dur / stride_sec)
            avg_log_prob = r["score"] / n_frames
            r["score"] = math.exp(avg_log_prob)
            # Keep only words whose centre falls inside this window's core span.
            # Words that land in the margin belong to a neighbouring window and
            # are dropped here, avoiding double-counting across windows.
            centre = (r["start"] + r["end"]) / 2.0
            if centre < rel_start or centre > rel_end:
                continue
            r["start"] += lo
            r["end"] += lo
            all_results.append(r)
            window_aligned += 1
        window_pct = (window_aligned * 100.0 / window_expected)\
            if window_expected else 100.0
        print(f"    → window {wi+1}: {window_aligned}/{window_expected} words "
              f"aligned ({window_pct:.1f}%)", flush=True)
        total_aligned += window_aligned

    all_results.sort(key=lambda r: r["start"])
    overall_pct = (total_aligned * 100.0 / total_expected) if total_expected else 0.0
    print(f"[✓] Aligned {total_aligned}/{total_expected} words "
          f"({overall_pct:.1f}% success rate)", flush=True)
    return all_results


def load_jsonl_for_alignment(path: Path) -> dict:
    chunks = []
    with open(path, encoding="utf-8") as f:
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


def segments_from_transcription(data: dict) -> list:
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


def build_full_text(segments) -> str:
    return " ".join(seg["text"] for seg in segments)


def merge_alignment(original_data: dict, word_results) -> dict:
    chunks = original_data.get("chunks", [])
    chunk_words_map = {i: [] for i in range(len(chunks))}
    unmatched_words = []

    for word in word_results:
        w_start = word["start"]
        w_end = word["end"]
        best_idx = -1
        best_overlap = -1.0
        for i, chunk in enumerate(chunks):
            ts = chunk.get("timestamp", [0, 0])
            c_start, c_end = ts[0], ts[1]
            overlap_start = max(w_start, c_start)
            overlap_end = min(w_end, c_end)
            overlap = max(0.0, overlap_end - overlap_start)
            word_dur = w_end - w_start
            if word_dur > 0 and overlap / word_dur > best_overlap:
                best_overlap = overlap / word_dur
                best_idx = i
        entry = {"word": word["text"], "start": w_start, "end": w_end, "score": word.get("score", 0.0)}
        if best_idx >= 0 and best_overlap > 0.3:
            chunk_words_map[best_idx].append(entry)
        else:
            unmatched_words.append(entry)

    enriched_chunks = []
    for i, chunk in enumerate(chunks):
        enriched_chunk = dict(chunk)
        enriched_chunk["words"] = chunk_words_map.get(i, [])
        enriched_chunks.append(enriched_chunk)

    output = dict(original_data)
    output["chunks"] = enriched_chunks
    output["word_segments"] = [
        {"word": w["text"], "start": w["start"], "end": w["end"], "score": w.get("score", 0.0)}
        for w in word_results
    ]
    if unmatched_words:
        output["unmatched_words"] = unmatched_words
    return output


def run_forced_alignment(args, aligned_jsonl_path: Path, out_path: Path) -> None:
    import torch as _torch

    global torch
    torch = _torch

    device = args.device
    if device == "auto":
        device = "cuda" if _torch.cuda.is_available() else "cpu"

    data = load_jsonl_for_alignment(aligned_jsonl_path)
    segments = segments_from_transcription(data)

    model, tokenizer = load_alignment_model(device, args.align_model)
    word_results = run_alignment(
        segments=segments,
        audio_path=os.path.abspath(args.audio),
        model=model,
        tokenizer=tokenizer,
        device=device,
        language=args.language,
        romanize=args.romanize,
        window_sec=getattr(args, "window_sec", 60.0),
        margin_sec=getattr(args, "align_margin", 0.5),
    )
    output_data = merge_alignment(data, word_results)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(output_data, f, ensure_ascii=False, indent=2)
    print(f"  → {out_path}")


# ─────────────────────────────────────────────────────────────────────────────
# Phase 3 — post-llm: enrich with alignment (007)
# ─────────────────────────────────────────────────────────────────────────────

def normalise_word(w: str) -> str:
    return re.sub(r"^[^\w]*|[^\w]*$", "", w).strip().lower()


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


def tokenise(text: str) -> list:
    return re.findall(r"[^\s]+", text)


def load_timeline(aligned_path: Path) -> list:
    with open(aligned_path, encoding="utf-8") as f:
        aligned = json.load(f)
    timeline = []
    for ws in aligned.get("word_segments", []):
        timeline.append({"word": ws["word"], "start": ws["start"], "end": ws["end"], "score": ws["score"]})
    for uw in aligned.get("unmatched_words", []):
        # "word" is the current key from align.py; "text" was used by an
        # older version — accept both so stale aligned files still work.
        timeline.append({"word": uw.get("word", uw.get("text")),
                         "start": uw["start"], "end": uw["end"], "score": uw["score"]})
    timeline.sort(key=lambda x: (x["start"], x["end"]))
    return timeline


def build_original_word_list(timeline, entry):
    orig_tokens = []
    for chunk in entry["input"]["chunks"]:
        orig_tokens.extend(tokenise(chunk["text"]))
    entry_start = entry["input"]["timestamp"][0]
    matched = []
    ti = 0
    n = len(timeline)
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
                if tw["score"] is not None and tw["score"] >= 1e-10:
                    matched.append({"word": tw["word"], "start": tw["start"], "end": tw["end"], "score": tw["score"]})
                else:
                    matched.append({"word": ot, "start": None, "end": None, "score": None})
                ti = idx + 1
                found = True
                break
        if not found:
            matched.append({"word": ot, "start": None, "end": None, "score": None})
    return matched


def build_llm_word_timings(orig_word_list, entry):
    """Map every LLM phrase word to a reliable original-word timing.

    The original greedy implementation walked a single forward-only cursor with a
    bounded lookahead window. Whenever the LLM inserted, removed or reordered a
    word (very common after correction), the cursor jumped ahead and *everything*
    after that point was unmapped — collapsing sentence-level coverage to ~55%.

    This version instead treats the whole entry as one global sequence-alignment
    problem: flatten every LLM word (with its sentence/part provenance) and align
    it to the original word list with a banded dynamic-programming alignment.
    Insertions, deletions and minor reorderings no longer cascade — the DP can
    recover and map the rest of the sentence. A diagonal band prevents a common
    word (e.g. "и", "в", "он") from being matched far from its true position.

    Returns the same shape the caller expects: per sentence → per part → a list
    of timing dicts (or None where no reliable timing could be found).
    """
    MIN_SIMILARITY = 0.55
    BAND = 25  # diagonal band (in words) — keep matches near their position

    # ---- 1. Flatten all LLM words with their (sentence, part) provenance. ----
    flat = []  # each: {"si": ..., "pi": ..., "word": str}
    for si, sent in enumerate(entry["llm"]["output"]):
        for pi, part in enumerate(sent.get("parts", [])):
            phrase = part.get("phrase", "").strip()
            if phrase:
                for w in tokenise(phrase):
                    flat.append({"si": si, "pi": pi, "word": w})

    m = len(flat)
    n = len(orig_word_list)
    if m == 0 or n == 0:
        # Build empty structure of the right shape so callers keep working.
        return [[[] for _ in sent.get("parts", [])]
                for sent in entry["llm"]["output"]]

    # ---- 2. Similarity matrix (exact > fuzzy; only reliable timings count). ----
    sim = [[0.0] * n for _ in range(m)]
    for i, f in enumerate(flat):
        wn = normalise_word(f["word"])
        if not wn:
            continue
        for j, ow in enumerate(orig_word_list):
            on = normalise_word(ow["word"])
            if not on or ow.get("start") is None:
                continue
            if on == wn:
                sim[i][j] = 2.0          # exact match — strongly preferred
            else:
                r = similarity_ratio(on, wn)
                if r >= MIN_SIMILARITY:
                    sim[i][j] = 0.5 + 0.5 * r   # fuzzy — weaker but useful

    # ---- 3. Banded global alignment (semi-global: skips are free). ----
    NEG = -1e9
    dp = [[NEG] * (n + 1) for _ in range(m + 1)]
    for j in range(n + 1):
        dp[0][j] = 0.0  # free skip of leading original words
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            if abs(j - i) > BAND:
                dp[i][j] = max(dp[i - 1][j], dp[i][j - 1])
                continue
            dp[i][j] = max(
                dp[i - 1][j - 1] + sim[i - 1][j - 1],  # match this LLM word
                dp[i - 1][j],                            # skip this LLM word
                dp[i][j - 1],                            # skip this original word
            )

    # Backtrack -> mapping from LLM flat index -> original word index.
    mapping = {}
    i, j = m, n
    while i > 0 and j > 0:
        if dp[i][j] == dp[i - 1][j]:
            i -= 1
        elif dp[i][j] == dp[i][j - 1]:
            j -= 1
        else:
            mapping[i - 1] = j - 1
            i -= 1
            j -= 1

    # ---- 4. Rebuild per-sentence / per-part structure. ----
    result = []
    fidx = 0  # index into `flat`, advanced in same order as we emit
    for sent in entry["llm"]["output"]:
        sent_timings = []
        for part in sent.get("parts", []):
            phrase = part.get("phrase", "").strip()
            if not phrase:
                sent_timings.append([])
                continue
            part_timings = []
            for pw in tokenise(phrase):
                ow = orig_word_list[mapping[fidx]] if fidx in mapping else None
                fidx += 1
                if ow is not None and ow.get("start") is not None:
                    part_timings.append({
                        "word": pw,
                        "start": ow["start"],
                        "end": ow["end"],
                        "score": ow.get("score"),
                    })
                else:
                    part_timings.append(None)
            sent_timings.append(part_timings)
        result.append(sent_timings)
    return result


def run_enrich_with_alignment(args, enriched_path: Path, aligned_path: Path, out_path: Path) -> None:
    with open(enriched_path, encoding="utf-8") as f:
        entries = [json.loads(line) for line in f]
    timeline = load_timeline(aligned_path)
    print(f"  → {len(timeline)} word entries in timeline")

    last_end_time = -1.0
    total_llm_all = 0
    matched_llm_all = 0
    for entry_idx, entry in enumerate(entries):
        if "output" not in entry.get("llm", {}):
            print(f"  Entry {entry_idx}: skipped (no LLM output)")
            continue
        orig_word_list = build_original_word_list(timeline, entry)
        llm_timings = build_llm_word_timings(orig_word_list, entry)
        total_llm = 0
        matched_llm = 0
        for sent_idx, sent in enumerate(entry["llm"]["output"]):
            parts = sent.get("parts", [])
            for part_idx, part in enumerate(parts):
                if sent_idx < len(llm_timings) and part_idx < len(llm_timings[sent_idx]):
                    raw_word_timing = llm_timings[sent_idx][part_idx]
                    cleaned = []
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
        print(f"  Entry {entry_idx}: LLM words matched: {matched_llm}/{total_llm} ({pct}%)")
        total_llm_all += total_llm
        matched_llm_all += matched_llm

    overall_pct = (matched_llm_all * 100.0 / total_llm_all) if total_llm_all else 0.0
    print(f"\n[✓] Overall mapping: {matched_llm_all}/{total_llm_all} LLM words "
          f"matched ({overall_pct:.1f}%)", flush=True)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False, indent=2)
    print(f"  → {out_path}")


# ─────────────────────────────────────────────────────────────────────────────
# Phase 3 — post-llm: package into ZIP
# ─────────────────────────────────────────────────────────────────────────────

def run_align(args) -> None:
    """Forced alignment (word-level timings) → 05_aligned.json."""
    output_dir = Path(args.output_dir).expanduser().resolve()
    audio_path = os.path.abspath(args.audio)
    if not os.path.isfile(audio_path):
        print(f"[✗] Audio file not found: {audio_path}", file=sys.stderr)
        sys.exit(1)
    base = base_from_audio(audio_path)
    jdir = job_dir(output_dir, base)
    jdir.mkdir(parents=True, exist_ok=True)

    aligned_jsonl = jdir / STAGE_ALIGNED_JSONL
    aligned_json = jdir / STAGE_ALIGNED_JSON

    if not aligned_jsonl.exists():
        print(f"[✗] {aligned_jsonl} not found — run 'post-llm' first "
              f"(it creates the timestamp alignment that 'align' needs).", file=sys.stderr)
        sys.exit(1)

    print(f"[*] Forced alignment (word-level timings) ...")
    run_forced_alignment(args, aligned_jsonl, aligned_json)
    print(f"\n[✓] align done. Result: {aligned_json}")


def run_post_llm(args) -> None:
    output_dir = Path(args.output_dir).expanduser().resolve()
    audio_path = os.path.abspath(args.audio)
    if not os.path.isfile(audio_path):
        print(f"[✗] Audio file not found: {audio_path}", file=sys.stderr)
        sys.exit(1)
    base = base_from_audio(audio_path)
    jdir = job_dir(output_dir, base)
    jdir.mkdir(parents=True, exist_ok=True)

    enriched_path = jdir / STAGE_ENRICHED
    aligned_jsonl = jdir / STAGE_ALIGNED_JSONL
    aligned_json = jdir / STAGE_ALIGNED_JSON
    final_path = jdir / STAGE_FINAL

    if not enriched_path.exists():
        print(f"[✗] {enriched_path} not found — run the 'llm' subcommand first.", file=sys.stderr)
        sys.exit(1)

    print(f"[1/3] Aligning LLM sentences to timestamps ...")
    run_align_timestamps(enriched_path, aligned_jsonl)

    if not aligned_json.exists():
        print(f"\n[i] {aligned_json} not found — forced alignment is a separate step now.",
              file=sys.stderr)
        print(f"    Run the 'align' subcommand to create it, then re-run 'post-llm'.",
              file=sys.stderr)
        print(f"    e.g. python workflow.py align --audio <file> [--device cuda]", file=sys.stderr)
        sys.exit(1)

    print(f"[2/3] Enriching with word-level timing ...")
    run_enrich_with_alignment(args, enriched_path, aligned_json, final_path)

    audio_name = args.audio_name or os.path.basename(audio_path)

    print(f"\nPackaging ZIP ...")
    zip_path = package_zip(output_dir, jdir, audio_path, args.zip_name,
                           audio_name, args.json_name)
    print(f"\n[✓] post-llm done. Final result: {zip_path}")


def package_zip(output_dir: Path, jdir: Path, audio_path: str,
                zip_name: str, audio_name: str, json_name: str) -> Path:
    """Package the final JSON + a copy of the source audio into a ZIP.

    The ZIP is written to <output_dir>/<zip_name> (default:
    007_enriched_with_timing.zip) and contains exactly two files:
      - the final JSON (06_final.json), renamed to *json_name*
      - the source audio, renamed to *audio_name*
    Those names are user-chosen via --json-name / --audio-name because the
    frontend reads them by name.
    """
    zip_path = output_dir / zip_name
    final_path = jdir / STAGE_FINAL
    if not final_path.exists():
        print(f"[✗] {final_path} not found — cannot package ZIP.", file=sys.stderr)
        sys.exit(1)
    if not os.path.isfile(audio_path):
        print(f"[✗] Audio file not found: {audio_path}", file=sys.stderr)
        sys.exit(1)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(final_path, arcname=json_name)
        print(f"  → {json_name} ({final_path.stat().st_size} bytes)")
        zf.write(audio_path, arcname=audio_name)
        print(f"  → {audio_name} ({os.path.getsize(audio_path)} bytes)")
    return zip_path


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────

def add_common_args(parser):
    parser.add_argument(
        "--output-dir", default=str(DEFAULT_OUTPUT_DIR),
        help="Root output directory (default: ./output). A per-job subfolder "
             "named after the audio base name is created inside.",
    )


def build_parser():
    parser = argparse.ArgumentParser(
        prog="workflow.py",
        description="Whisper → LLM → alignment pipeline in a single script.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # --- pre-llm ---
    p_pre = sub.add_parser("pre-llm", help="Transcribe + chunk grouping (before LLM).")
    add_common_args(p_pre)
    p_pre.add_argument("--audio", required=True, help="Path to audio file (e.g. kap1.mp3)")
    p_pre.add_argument("--model", default="openai/whisper-large-v3-turbo", help="Hugging Face model ID")
    p_pre.add_argument("--language", default=None, help="Force language code (e.g. 'ru')")
    p_pre.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"])
    p_pre.add_argument("--force", action="store_true", help="Re-transcribe even if 01_transcribe.json exists")
    p_pre.set_defaults(func=run_pre_llm)

    # --- llm ---
    p_llm = sub.add_parser("llm", help="LLM enrichment (resumable).")
    add_common_args(p_llm)
    p_llm.add_argument("--base", default=None,
                       help="Job base name (audio stem). If omitted, the job directory is auto-detected "
                            "(the subdirectory under --output-dir containing a groups file).")
    p_llm.add_argument("--model", default=None, help=f"Override Gemini model (default: {GEMINI_MODEL})")
    p_llm.add_argument("--retries", type=int, default=LLM_RETRIES, help="Retries per line")
    p_llm.add_argument("--limit", type=int, default=None,
                       help="Max number of NEW LLM requests to send in this run "
                            "(resume-safe: skips already-processed lines).")
    p_llm.set_defaults(func=run_llm)

    # --- post-llm ---
    p_post = sub.add_parser("post-llm", help="Timestamp alignment + word-timing enrichment → ZIP (run 'align' first).")
    add_common_args(p_post)
    p_post.add_argument("--audio", required=True, help="Path to audio file (e.g. kap1.mp3)")
    p_post.add_argument("--language", default="rus", help="Forced-alignment language (ISO 639-3, default: rus)")
    p_post.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"])
    p_post.add_argument("--align-model", default=None, help="Override forced-alignment model")
    p_post.add_argument(
        "--romanize", action=argparse.BooleanOptionalAction, default=True,
        help="Romanize non-Latin scripts before alignment (default: on). "
             "The mms forced-aligner tokenizer is Latin-only, so this is required "
             "for Russian/Cyrillic. Pass --no-romanize to disable.",
    )
    p_post.add_argument(
        "--zip-name", default="007_enriched_with_timing.zip",
        help="Output ZIP filename, written directly under --output-dir "
             "(default: 007_enriched_with_timing.zip).",
    )
    p_post.add_argument(
        "--audio-name", default=None,
        help="Name of the audio file inside the ZIP (default: the source audio's "
             "base name). Relevant for the frontend.",
    )
    p_post.add_argument(
        "--json-name", default="final.json",
        help="Name of the final JSON file inside the ZIP (default: final.json). "
             "Relevant for the frontend.",
    )
    p_post.set_defaults(func=run_post_llm)

    # --- align ---
    p_align = sub.add_parser("align", help="Forced alignment (word-level timings).")
    add_common_args(p_align)
    p_align.add_argument("--audio", required=True, help="Path to audio file (e.g. kap1.mp3)")
    p_align.add_argument("--language", default="rus", help="Forced-alignment language (ISO 639-3, default: rus)")
    p_align.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"])
    p_align.add_argument("--align-model", default=None, help="Override forced-alignment model")
    p_align.add_argument(
        "--romanize", action=argparse.BooleanOptionalAction, default=True,
        help="Romanize non-Latin scripts before alignment (default: on). "
             "The mms forced-aligner tokenizer is Latin-only, so this is required "
             "for Russian/Cyrillic. Pass --no-romanize to disable.",
    )
    p_align.add_argument(
        "--window-sec", type=float, default=60.0,
        help="Align audio in independent windows of at most this many seconds "
             "(default: 60). Prevents the whole-file CTC drift that drops a "
             "trailing span of words on long audio.",
    )
    p_align.add_argument(
        "--align-margin", type=float, default=0.5,
        help="Extra seconds of audio padded to each side of a window so boundary "
             "words are not cut off (default: 0.5).",
    )
    p_align.set_defaults(func=run_align)

    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()

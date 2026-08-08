#!/usr/bin/env python3
"""
workflow2.py — next-generation end-to-end whisper → LLM → word-level alignment.

This is a front-to-back rewrite of workflow.py built around **faster-whisper
native word-level timestamps**, which eliminates the fragile, drift-prone
MMS-300m forced-alignment stage entirely. It also generalises the LLM step to
any OpenAI-compatible endpoint (Gemini, OpenAI, vLLM, Ollama, LM Studio, ...)
and lets you toggle reasoning on/off per run.

Pipeline stages (each is resumable / independently re-runnable):

  transcribe : faster-whisper → word-level timestamps + whisper chunks.
               Produces 01_transcribe.json (chunk text+times, word_segments).
  group      : group chunks into LLM-sized paragraphs.
               Produces 02_groups.jsonl (same schema as workflow.py).
  llm        : enrich each group via an OpenAI-compatible endpoint.
               Produces 03_enriched.jsonl (same schema as workflow.py).
  align      : map every LLM phrase word to a word-level audio timestamp
               (bypasses forced alignment entirely — timestamps come from
               faster-whisper). Produces 04_aligned.jsonl.
  enrich     : merge timings into the LLM output → 06_final.json.
               Produces 06_final.json.
  post       : run align + enrich, then package a ZIP for the frontend.
               Produces 007_enriched_with_timing.zip.

Output organisation is identical to workflow.py so the existing frontend keeps
working unchanged:

  <output-dir>/<base>/
    01_transcribe.json   whisper chunks + word_segments (word-level times)
    02_groups.jsonl      chunk groups (input to LLM step)
    03_enriched.jsonl    LLM-enriched groups
    04_aligned.jsonl     LLM sentences with word-level timings
    06_final.json        final enriched-with-timing result
  <output-dir>/<zip-name>.zip   ZIP package: final JSON + audio copy

LLM provider configuration
--------------------------
The LLM step works with any OpenAI-compatible chat-completions endpoint. All
settings come from environment variables (no secrets in the CLI):

  LLM_BASE_URL   e.g. https://generativelanguage.googleapis.com/v1beta/openai/
                       (Gemini OpenAI-compat), https://api.openai.com/v1,
                       http://localhost:8000/v1, ...
  LLM_API_KEY    API key (Gemini: any non-empty string is fine)
  LLM_MODEL      model id, e.g. gemini-3.1-flash-lite, gpt-4o-mini, local/model
  LLM_PROVIDER   optional label recorded in the output (defaults to a slug of
                 LLM_BASE_URL). Defaults to "gemini" if unset and base url
                 contains "generativelanguage".
  LLM_REASONING  if "1"/"true", request reasoning support on the endpoint.
                 Most OpenAI-compat endpoints ignore it; some (recent Gemini
                 models) accept it via body fields.

Reasoning is additionally toggleable per invocation with --reasoning / --no-reasoning.

Note: the transcription step reads the cached faster-whisper CTranslate2 model.
Use --model to point at a directory (e.g. ./ct2-turbo) that was converted from a
HF safetensors whisper checkpoint, or at a Hugging Face repo id readable by
faster-whisper.

The Nix/CUDA environment (nix-provided libz/libstdc++/ffmpeg + cublas12) is
injected by sourcing .venv-env.sh inside run-in-env.sh. See run-in-env.sh.
"""

import argparse
import json
import math
import os
import re
import sys
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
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
STAGE_FINAL = "06_final.json"

SYSTEM_PROMPT_FILE = Path("system-prompt.txt")
LLM_RETRIES = 5
LLM_RETRY_DELAY_SEC = 5
GROUP_MIN_WORDS = 30
GROUP_MAX_WORDS = 80

# faster-whisper model: a local CTranslate2 dir (preferred) or a HF repo id
DEFAULT_MODEL = os.environ.get("WHISPER_MODEL", "./ct2-turbo")


def env_flag(name: str, default: bool = False) -> bool:
    v = os.environ.get(name, "")
    if v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def job_dir(output_dir: Path, base: str) -> Path:
    return output_dir / base


def resolve_job_dir(output_dir: Path, base: Optional[str]) -> Path:
    """Return the job directory for a run (mirrors workflow.py)."""
    if base:
        return job_dir(output_dir, base)
    candidates = sorted(
        p for p in output_dir.iterdir()
        if p.is_dir() and (p / STAGE_GROUPS).exists()
    ) if output_dir.is_dir() else []
    if not candidates:
        print(f"[i] No job directory with a '{STAGE_GROUPS}' file found under {output_dir}.",
              file=sys.stderr)
        print(f"    Run 'transcribe' first, or pass --base <name>.", file=sys.stderr)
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
# Stage 1 — transcribe (faster-whisper, word-level timestamps)
# ─────────────────────────────────────────────────────────────────────────────

def _resolve_device(device: str) -> str:
    if device != "auto":
        return device
    import torch
    return "cuda" if torch.cuda.is_available() else "cpu"


def transcribe_audio(
    audio_path: str,
    model_id: str,
    device: str = "auto",
    language: Optional[str] = None,
    compute_type: Optional[str] = None,
    vad: bool = True,
    beam_size: int = 5,
) -> dict:
    """Run faster-whisper and return the raw result dict.

    Returns the same shape as workflow.py's transcribe_audio plus a
    "word_segments" array:
      chunks: [{"timestamp": [start,end], "text": str}, ...]  (whisper segments)
      word_segments: [{"word","start","end","score"}, ...]     (word-level times)
      text, duration, language
    """
    from faster_whisper import WhisperModel

    device = _resolve_device(device)
    if compute_type is None:
        compute_type = "int8" if device == "cuda" else "int8"

    print(f"[*] Loading model {model_id} on {device} ({compute_type}) ...", flush=True)
    model = WhisperModel(
        model_id,
        device=device,
        compute_type=compute_type,
        local_files_only=True,
    )

    print(f"[*] Transcribing {os.path.basename(audio_path)} ...", flush=True)
    start = time.time()
    segments, info = model.transcribe(
        audio_path,
        language=language,
        word_timestamps=True,
        vad_filter=vad,
        beam_size=beam_size,
    )

    chunks = []
    word_segments = []
    for seg in segments:
        s = seg.start
        e = seg.end
        text = (seg.text or "").strip()
        # Whisper sometimes returns no ending timestamp; guard against that.
        e = e if e is not None and e >= s else s
        if text:
            chunks.append({"timestamp": [s, e], "text": text})
        for w in (seg.words or []):
            w_end = w.end if w.end is not None and w.end >= w.start else w.start
            word_segments.append({
                "word": w.word,
                "start": w.start,
                "end": w_end,
                "score": w.probability if w.probability is not None else 0.0,
            })

    elapsed = time.time() - start
    dur = float(info.duration or 0)
    if dur > 0:
        print(f"[✓] Transcribed {dur:.1f}s audio in {elapsed:.1f}s "
              f"(RT={elapsed / max(dur, 1e-9):.2f}x)")
    else:
        print(f"[✓] Transcribed in {elapsed:.1f}s")

    return {
        "text": (info.language or ""),
        "language": info.language,
        "duration": dur,
        "chunks": chunks,
        "word_segments": word_segments,
    }


def run_transcribe(args) -> None:
    audio_path = os.path.abspath(args.audio)
    if not os.path.isfile(audio_path):
        print(f"[✗] Audio file not found: {audio_path}", file=sys.stderr)
        sys.exit(1)

    output_dir = Path(args.output_dir).expanduser().resolve()
    base = base_from_audio(audio_path)
    jdir = job_dir(output_dir, base)
    jdir.mkdir(parents=True, exist_ok=True)

    transcribe_path = jdir / STAGE_TRANSCRIBE
    if transcribe_path.exists() and not args.force:
        print(f"[i] Using existing transcription: {transcribe_path}")
        return

    result = transcribe_audio(
        audio_path, args.model, args.device,
        language=args.language, compute_type=args.compute_type,
        vad=not args.no_vad, beam_size=args.beam_size,
    )
    with open(transcribe_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"  → {transcribe_path}")
    print(f"[✓] transcribe done. {len(result['chunks'])} chunks, "
          f"{len(result['word_segments'])} word segments")


# ─────────────────────────────────────────────────────────────────────────────
# Stage 2 — group chunks into LLM paragraphs
# ─────────────────────────────────────────────────────────────────────────────

def chunks_into_groups(chunks, min_words: int, max_words: int):
    """Group whisper chunks into paragraphs (same rule as workflow.py)."""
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


def run_group(args) -> None:
    output_dir = Path(args.output_dir).expanduser().resolve()
    audio_path = os.path.abspath(args.audio) if getattr(args, "audio", None) else None
    base = base_from_audio(audio_path) if audio_path else (args.base or _single_job_name(output_dir))
    jdir = job_dir(output_dir, base)
    jdir.mkdir(parents=True, exist_ok=True)

    transcribe_path = jdir / STAGE_TRANSCRIBE
    if not transcribe_path.exists():
        print(f"[✗] {transcribe_path} not found — run 'transcribe' first.", file=sys.stderr)
        sys.exit(1)
    with open(transcribe_path, encoding="utf-8") as f:
        result = json.load(f)

    chunks = result.get("chunks", [])
    if not chunks:
        print(f"[✗] No chunks in {transcribe_path}", file=sys.stderr)
        sys.exit(1)

    groups = chunks_into_groups(chunks, getattr(args, "min_words", GROUP_MIN_WORDS),
                                getattr(args, "max_words", GROUP_MAX_WORDS))
    records = [group_to_record(g) for g in groups]

    groups_path = jdir / STAGE_GROUPS
    with open(groups_path, "w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"  → {groups_path}")
    print_group_statistics(records)
    print(f"\n[✓] group done. Next: run the 'llm' subcommand.")


def _single_job_name(output_dir: Path) -> str:
    candidates = sorted(
        p for p in output_dir.iterdir()
        if p.is_dir() and (p / STAGE_TRANSCRIBE).exists()
    ) if output_dir.is_dir() else []
    if len(candidates) != 1:
        print("[✗] Could not auto-detect job. Pass --base <name>.", file=sys.stderr)
        sys.exit(1)
    return candidates[0].name


# ─────────────────────────────────────────────────────────────────────────────
# Stage 3 — LLM enrichment (OpenAI-compatible, reasoning toggleable)
# ─────────────────────────────────────────────────────────────────────────────

class SentencePart(BaseModel):
    phrase: str = Field(description="Word or short idiom (MUST match substring in 'sentence' exactly).")
    translation: str = Field(description="Deutsche Übersetzung in diesem Kontext.")
    role: str = Field(description="Grammatical analysis using concise abbreviations.")
    lemma: Optional[str] = Field(default=None)
    lemTrans: Optional[str] = Field(default=None)
    context: Optional[str] = Field(default=None)

    @model_validator(mode="after")
    def check_lemTrans_with_lemma(self):
        # Relaxed: a lemma may be present without lemTrans (e.g. proper nouns,
        # uninflected function words). The frontend renders missing lemTrans as
        # '—' and treats it as an "unknown" reveal state, so this is safe and
        # avoids hard failures / wasted retries with models that give lemma but
        # no translation. Keep for validation only when both present:
        return self


class Sentence(BaseModel):
    sentence: str = Field(description="Corrected and punctuated Russian sentence.")
    translation: str = Field(description="Deutsche Übersetzung des ganzen Satzes.")
    parts: List[SentencePart] = Field(description="Grammatical breakdown of every word/idiom.")


SentenceArray = TypeAdapter(List[Sentence])


def sentence_array_schema() -> dict:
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
    if not path.exists():
        return 0
    count = 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                count += 1
    return count


def llm_config_from_env():
    """Resolve LLM provider settings from environment variables."""
    base_url = os.environ.get("LLM_BASE_URL", "").strip().rstrip("/")
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    model = os.environ.get("LLM_MODEL", "").strip()
    provider = os.environ.get("LLM_PROVIDER", "").strip()
    reasoning = env_flag("LLM_REASONING", False)

    if not base_url:
        # Default to Gemini's OpenAI-compatible endpoint if a key exists.
        key = api_key or os.environ.get("GEMINI_API_KEY", "").strip()
        if key:
            base_url = "https://generativelanguage.googleapis.com/v1beta/openai"
            api_key = key
            provider = provider or "gemini"
        else:
            print("[✗] LLM_BASE_URL not set (and no Gemini key found). "
                  "Set LLM_BASE_URL/LLM_API_KEY/LLM_MODEL.", file=sys.stderr)
            sys.exit(1)

    if not provider:
        if "generativelanguage" in base_url:
            provider = "gemini"
        else:
            # crude slug of the host
            provider = re.sub(r"https?://", "", base_url).split("/")[0] or "openai"
    return {"base_url": base_url, "api_key": api_key, "model": model,
            "provider": provider, "reasoning": reasoning,
            "suppress_thinking": env_flag("LLM_SUPPRESS_THINKING", True)}


def call_llm_structured(cfg: dict, system_prompt_text: str, user_text: str,
                        model: str, reasoning: bool) -> str:
    """Call an OpenAI-compatible chat-completions endpoint.

    Uses the JSON-schema response_format where supported; falls back to a plain
    JSON text request otherwise. Returns the raw JSON string from the model.
    """
    import urllib.request
    import urllib.error

    base_url = cfg["base_url"]
    api_key = cfg["api_key"]
    url = f"{base_url}/chat/completions"

    schema = sentence_array_schema()
    messages = [
        {"role": "system", "content": system_prompt_text},
        {"role": "user", "content": user_text},
    ]

    body = {
        "model": model,
        "messages": messages,
        "temperature": 0.0,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "sentences",
                "strict": True,
                "schema": schema,
            },
        },
    }

    if reasoning:
        body["reasoning_effort"] = "medium"
        body["reasoning"] = True

    # vLLM serving a reasoning model (e.g. DeepSeek-V4-Flash): by default the
    # model emits huge thinking traces that waste tokens. Suppress internal
    # thinking via chat_template_kwargs when configured. Harmless if the
    # endpoint ignores it.
    if cfg.get("suppress_thinking"):
        body["chat_template_kwargs"] = {"enable_thinking": False}

    data = json.dumps(body).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:2000]
        raise RuntimeError(f"LLM HTTP {e.code}: {detail}") from e

    # OpenAI chat format
    if isinstance(payload, dict) and "choices" in payload:
        content = payload["choices"][0].get("message", {}).get("content")
        if content is None:
            # Reasoning-only content? Gemini may put reasoning elsewhere.
            raise RuntimeError("LLM returned no 'message.content'")
        return content.strip()

    # Some compatible endpoints return the array directly.
    if isinstance(payload, list):
        return json.dumps(payload, ensure_ascii=False)

    raise RuntimeError(f"Unrecognised LLM response shape: {type(payload).__name__}")


def build_output_record(input_line: str, llm_text: str, model: str,
                        provider: str, reasoning: bool, validated: bool = False) -> dict:
    input_obj = json.loads(input_line)
    record = {
        "input": input_obj,
        "llm": {"model": model, "provider": provider, "reasoning": reasoning},
    }
    if validated:
        record["llm"]["output"] = json.loads(llm_text)
    else:
        record["llm"]["raw_text"] = llm_text
    return record


def run_llm(args) -> None:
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
        print(f"ERROR: Input file not found: {input_path} (run 'group' first)", file=sys.stderr)
        sys.exit(1)
    input_lines = load_input_lines(input_path)
    total = len(input_lines)
    print(f"Loaded {total} lines from {input_path}")

    cfg = llm_config_from_env()
    model = args.model or cfg["model"] or DEFAULT_LLM_MODEL(cfg)
    reasoning = args.reasoning if args.reasoning is not None else cfg["reasoning"]
    print(f"[*] Provider : {cfg['provider']}")
    print(f"[*] Base URL : {cfg['base_url']}")
    print(f"[*] Model    : {model}")
    print(f"[*] Reasoning: {'ON' if reasoning else 'OFF'}")

    start_index = count_existing_output(output_path)
    end_index = total
    if args.limit is not None:
        end_index = min(total, start_index + args.limit)
        print(f"  --limit {args.limit}: will send at most {args.limit} new request(s) "
              f"(lines {start_index}..{end_index})")
    if start_index >= end_index:
        print("Nothing to do — all requested lines are already processed.")
        return

    output_path.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if start_index > 0 else "w"

    concurrency = getattr(args, "concurrency", None) or 1
    if concurrency < 1:
        concurrency = 1

    def process_line(i: int):
        """Process one group; returns a JSON-line string. Never raises."""
        line = input_lines[i]
        text_obj = json.loads(line)
        user_text = text_obj.get("text", "")

        if not user_text.strip():
            print(f"  [{i+1}/{total}] SKIP (empty text)", flush=True)
            record = build_output_record(line, "", model, cfg["provider"], reasoning)
            return json.dumps(record, ensure_ascii=False)

        last_error = None
        validated = False
        llm_text = ""
        retries = args.retries or LLM_RETRIES

        for attempt in range(1, retries + 1):
            try:
                raw = call_llm_structured(cfg, system_prompt_text, user_text,
                                          model, reasoning)
                llm_text = _strip_code_fence(raw)
                SentenceArray.validate_json(llm_text)
                validated = True
                last_error = None
                break
            except Exception as exc:
                last_error = exc
                print(f"  [{i+1}/{total}] Attempt {attempt}/{retries} failed: {exc}",
                      flush=True)
                if attempt < retries:
                    time.sleep(LLM_RETRY_DELAY_SEC * attempt)

        word_count = len(user_text.split())
        preview = user_text[:80].replace("\n", " ")
        status = "OK" if validated else "PARSE_ERROR" if last_error else "ERROR"
        print(f"  [{i+1}/{total}] {status} ({word_count:3d} words) {preview}…", flush=True)

        if not llm_text:
            llm_text = f"__LLM_ERROR__: {last_error}"

        record = build_output_record(line, llm_text, model, cfg["provider"],
                                     reasoning, validated=validated)
        if validated:
            for sent in record["llm"]["output"]:
                for part in sent["parts"]:
                    # vLLM may omit optional/None fields entirely; pop is safe.
                    if part.get("lemma") is None:
                        part.pop("lemma", None)
                    if part.get("lemTrans") is None:
                        part.pop("lemTrans", None)
                    if part.get("context") is None:
                        part.pop("context", None)
        return json.dumps(record, ensure_ascii=False)

    # Ordered writer: results arrive out of order from the pool, but we write
    # them to disk in input order (index 0,1,2,...) so that count_existing_output
    # still matches line-to-input mapping for resumption.
    write_lock = threading.Lock()
    with open(output_path, mode, encoding="utf-8") as out_f, \
            ThreadPoolExecutor(max_workers=concurrency) as pool:
        pending = {}
        with write_lock:
            next_to_write = start_index
        futures = {}
        for i in range(start_index, end_index):
            futures[pool.submit(process_line, i)] = i

        for fut in as_completed(futures):
            i = futures[fut]
            try:
                line_out = fut.result()
            except Exception as exc:
                print(f"  [{i+1}/{total}] worker crashed: {exc}", flush=True)
                line_out = json.dumps(
                    build_output_record(input_lines[i], f"__LLM_ERROR__: {exc}",
                                        model, cfg["provider"], reasoning))
            with write_lock:
                pending[i] = line_out
                while next_to_write in pending:
                    out_f.write(pending.pop(next_to_write) + "\n")
                    out_f.flush()
                    next_to_write += 1

    print(f"\nDone. Enriched JSONL written to {output_path}")
    if end_index < total:
        print(f"  {total - end_index} line(s) remain. Re-run 'llm' to continue.")


def DEFAULT_LLM_MODEL(cfg: dict) -> str:
    if cfg["provider"] == "gemini":
        return os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
    return "gpt-4o-mini"


def _strip_code_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t)
        t = t.strip()
    return t


# ─────────────────────────────────────────────────────────────────────────────
# Stage 4 — align LLM words to word-level timestamps (no forced alignment)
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


def load_timeline(transcribe_path: Path) -> list:
    """Load word-level timing straight from faster-whisper output."""
    with open(transcribe_path, encoding="utf-8") as f:
        data = json.load(f)
    timeline = [
        {"word": w["word"], "start": w["start"], "end": w["end"], "score": w.get("score", 0.0)}
        for w in data.get("word_segments", [])
    ]
    timeline.sort(key=lambda x: (x["start"], x["end"]))
    return timeline


def build_original_word_list(timeline, entry, margin: float = 20.0, fwd: int = 40):
    """Map every original (whisper) word in this entry to a timeline timing.

    The timeline is first scoped to this entry's audio window (its chunk
    timestamps +/- margin) so entries deep into a long file still align instead
    of being unable to bridge to their position in a global timeline of
    thousands of words. Words are then matched with a bounded forward greedy
    walk (exact normalised match first, fuzzy fallback), which tolerates the
    small divergences between the chunk text and the word_segments timeline
    (the banded DP in earlier versions failed to map entries deep in the file).
    """
    orig_tokens = []
    for chunk in entry["input"]["chunks"]:
        orig_tokens.extend(tokenise(chunk["text"]))

    m = len(orig_tokens)
    if m == 0:
        return []

    # Scope the timeline to this entry's audio span (+/- margin seconds).
    ts = [c.get("timestamp", [0, 0]) for c in entry["input"].get("chunks", [])]
    win_start = min((t[0] for t in ts), default=0.0)
    win_end = max((t[1] if len(t) > 1 and t[1] is not None else t[0] for t in ts),
                  default=win_start)
    scoped = [tw for tw in timeline
              if tw["start"] >= win_start - margin and tw["end"] <= win_end + margin]
    if not scoped:
        scoped = [tw for tw in timeline
                  if win_start - margin * 4 <= tw["end"] <= win_end + margin * 4]
    n = len(scoped)
    if n == 0:
        return [{"word": t, "start": None, "end": None, "score": None}
                for t in orig_tokens]

    cursor = 0
    out = []
    for ot in orig_tokens:
        wn = normalise_word(ot)
        matched = -1
        if wn:
            # bounded forward search; exact match wins, fuzzy remembered as fallback
            fuzzy = -1
            limit = min(n, cursor + fwd)
            j = cursor
            while j < limit:
                on = normalise_word(scoped[j]["word"])
                if on == wn:
                    matched = j
                    break
                if on and fuzzy < 0 and similarity_ratio(on, wn) >= 0.55:
                    fuzzy = j
                j += 1
            if matched < 0:
                matched = fuzzy if fuzzy >= 0 else -1

        if matched >= 0 and scoped[matched]["score"] is not None \
                and scoped[matched]["score"] >= 1e-10:
            tw = scoped[matched]
            out.append({"word": tw["word"], "start": tw["start"],
                        "end": tw["end"], "score": tw["score"]})
            cursor = matched + 1
        else:
            out.append({"word": ot, "start": None, "end": None, "score": None})
    return out


def build_llm_word_timings(orig_word_list, entry):
    """Map every LLM phrase word to a timing via banded DP (as in workflow.py)."""
    MIN_SIMILARITY = 0.55
    BAND = 25

    flat = []
    for si, sent in enumerate(entry["llm"]["output"]):
        for pi, part in enumerate(sent.get("parts", [])):
            phrase = part.get("phrase", "").strip()
            if phrase:
                for w in tokenise(phrase):
                    flat.append({"si": si, "pi": pi, "word": w})

    m = len(flat)
    n = len(orig_word_list)
    if m == 0 or n == 0:
        return [[[] for _ in sent.get("parts", [])] for sent in entry["llm"]["output"]]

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
                sim[i][j] = 2.0
            else:
                r = similarity_ratio(on, wn)
                if r >= MIN_SIMILARITY:
                    sim[i][j] = 0.5 + 0.5 * r

    NEG = -1e9
    dp = [[NEG] * (n + 1) for _ in range(m + 1)]
    for j in range(n + 1):
        dp[0][j] = 0.0
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            if abs(j - i) > BAND:
                dp[i][j] = max(dp[i - 1][j], dp[i][j - 1])
                continue
            dp[i][j] = max(dp[i - 1][j - 1] + sim[i - 1][j - 1],
                           dp[i - 1][j], dp[i][j - 1])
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

    result = []
    fidx = 0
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
                    part_timings.append({"word": pw, "start": ow["start"],
                                         "end": ow["end"], "score": ow.get("score")})
                else:
                    part_timings.append(None)
            sent_timings.append(part_timings)
        result.append(sent_timings)
    return result


def run_align(args) -> None:
    """Map LLM words to word-level timestamps → 04_aligned.jsonl.

    04_aligned.jsonl has the SAME structure as 03_enriched.jsonl (one record per
    group: {"input": ..., "llm": {"output": [...]}, ...}), with a
    "word_timing" array injected into every part that could be mapped. Keeping
    the same layout means no fragile cross-file text matching is needed later.
    """
    output_dir = Path(args.output_dir).expanduser().resolve()
    jdir = resolve_job_dir(output_dir, args.base)

    enriched_path = jdir / STAGE_ENRICHED
    transcribe_path = jdir / STAGE_TRANSCRIBE
    out_path = jdir / STAGE_ALIGNED_JSONL

    if not enriched_path.exists():
        print(f"[✗] {enriched_path} not found — run 'llm' first.", file=sys.stderr)
        sys.exit(1)
    if not transcribe_path.exists():
        print(f"[✗] {transcribe_path} not found — run 'transcribe' first.", file=sys.stderr)
        sys.exit(1)

    timeline = load_timeline(transcribe_path)
    print(f"[*] {len(timeline)} word segments in timeline")

    with open(enriched_path, encoding="utf-8") as f:
        entries = [json.loads(line) for line in f]

    out_path.parent.mkdir(parents=True, exist_ok=True)
    # Truncate once up front: align is a full (non-resumable) recompute.
    with open(out_path, "w", encoding="utf-8") as _f:
        _f.write("")

    last_end = -1.0
    total_all = 0
    matched_all = 0
    for entry_idx, entry in enumerate(entries):
        if "output" not in entry.get("llm", {}):
            print(f"  Entry {entry_idx}: skipped (no LLM output)")
            continue
        # Work on a deep copy so the source 03 file is never mutated.
        rec = json.loads(json.dumps(entry))
        owl = build_original_word_list(timeline, rec)
        llm_timings = build_llm_word_timings(owl, rec)
        total = 0
        matched = 0
        for sent_idx, sent in enumerate(rec["llm"]["output"]):
            parts = sent.get("parts", [])
            for part_idx, part in enumerate(parts):
                if sent_idx < len(llm_timings) and part_idx < len(llm_timings[sent_idx]):
                    raw = llm_timings[sent_idx][part_idx]
                    cleaned = []
                    for t in raw:
                        if t is not None and t["start"] >= last_end - 0.01 and t["end"] > t["start"]:
                            cleaned.append(t)
                            last_end = max(last_end, t["end"])
                    part["word_timing"] = cleaned
                    total += len(cleaned)
                    matched += sum(1 for c in cleaned if c is not None)
                else:
                    part.setdefault("word_timing", [])
        pct = matched * 100 // total if total else 0
        print(f"  Entry {entry_idx}: LLM words mapped: {matched}/{total} ({pct}%)")
        with open(out_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        total_all += total
        matched_all += matched

    overall = (matched_all * 100.0 / total_all) if total_all else 0.0
    print(f"\n[✓] align done. Mapping: {matched_all}/{total_all} words ({overall:.1f}%)")
    print(f"  → {out_path}")


# ─────────────────────────────────────────────────────────────────────────────
# Stage 5 — enrich final
# ─────────────────────────────────────────────────────────────────────────────

def run_enrich(args) -> None:
    """Final JSON from the aligned records → 06_final.json."""
    output_dir = Path(args.output_dir).expanduser().resolve()
    jdir = resolve_job_dir(output_dir, args.base)

    align_path = jdir / STAGE_ALIGNED_JSONL
    final_path = jdir / STAGE_FINAL

    if not align_path.exists():
        print(f"[✗] {align_path} not found — run 'align' first.", file=sys.stderr)
        sys.exit(1)

    with open(align_path, encoding="utf-8") as f:
        final_entries = [json.loads(line) for line in f]

    final_path.parent.mkdir(parents=True, exist_ok=True)
    with open(final_path, "w", encoding="utf-8") as f:
        json.dump(final_entries, f, ensure_ascii=False, indent=2)
    print(f"  → {final_path}")
    print(f"[✓] enrich done. Final: {final_path}")


# ─────────────────────────────────────────────────────────────────────────────
# Stage post — align + enrich + package ZIP
# ─────────────────────────────────────────────────────────────────────────────

def package_zip(output_dir: Path, jdir: Path, audio_path: str,
                zip_name: str, audio_name: str, json_name: str) -> Path:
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


def run_post(args) -> None:
    output_dir = Path(args.output_dir).expanduser().resolve()
    audio_path = os.path.abspath(args.audio)
    if not os.path.isfile(audio_path):
        print(f"[✗] Audio file not found: {audio_path}", file=sys.stderr)
        sys.exit(1)
    base = args.base or base_from_audio(audio_path)
    jdir = job_dir(output_dir, base)
    jdir.mkdir(parents=True, exist_ok=True)

    run_align(args)
    run_enrich(args)

    zip_path = package_zip(
        output_dir, jdir, audio_path,
        args.zip_name, args.audio_name or os.path.basename(audio_path), args.json_name,
    )
    print(f"\n[✓] post done. Final result: {zip_path}")


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────

def add_common_args(parser):
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR),
                        help="Root output directory (default: ./output)")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="workflow2.py",
        description="Whisper → LLM → word-level alignment (faster-whisper, provider-agnostic).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # --- transcribe ---
    p = sub.add_parser("transcribe", help="Transcribe with faster-whisper (word-level timestamps).")
    add_common_args(p)
    p.add_argument("--audio", required=True, help="Path to audio file")
    p.add_argument("--model", default=DEFAULT_MODEL,
                   help="CT2 model dir or HF repo id (default: ./ct2-turbo)")
    p.add_argument("--language", default=None, help="Force language code (e.g. 'ru')")
    p.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"])
    p.add_argument("--compute-type", default=None, help="int8/float16/float32")
    p.add_argument("--beam-size", type=int, default=5)
    p.add_argument("--no-vad", action="store_true", help="Disable VAD filtering")
    p.add_argument("--force", action="store_true", help="Re-transcribe even if file exists")
    p.set_defaults(func=run_transcribe)

    # --- group ---
    p = sub.add_parser("group", help="Group chunks into LLM paragraphs.")
    add_common_args(p)
    p.add_argument("--base", default=None, help="Job base name (audio stem)")
    p.add_argument("--audio", default=None, help="Audio path (to derive base if --base absent)")
    p.add_argument("--min-words", type=int, default=GROUP_MIN_WORDS)
    p.add_argument("--max-words", type=int, default=GROUP_MAX_WORDS)
    p.set_defaults(func=run_group)

    # --- llm ---
    p = sub.add_parser("llm", help="Enrich groups via OpenAI-compatible endpoint (resumable).")
    add_common_args(p)
    p.add_argument("--base", default=None, help="Job base name (auto-detect if omitted)")
    p.add_argument("--model", default=None, help="Override LLM_MODEL")
    p.add_argument("--retries", type=int, default=LLM_RETRIES)
    p.add_argument("--limit", type=int, default=None, help="Max NEW requests this run")
    p.add_argument("--concurrency", "-j", type=int, default=None,
                   help="Max parallel requests to the endpoint (default: 1)")
    p.add_argument("--reasoning", dest="reasoning", action=argparse.BooleanOptionalAction,
                   default=None,
                   help="Enable/disable reasoning (default: LLM_REASONING env or off)")
    p.set_defaults(func=run_llm)

    # --- align ---
    p = sub.add_parser("align", help="Map LLM words to word-level timestamps.")
    add_common_args(p)
    p.add_argument("--base", default=None, help="Job base name (auto-detect if omitted)")
    p.set_defaults(func=run_align)

    # --- enrich ---
    p = sub.add_parser("enrich", help="Merge alignments into final JSON.")
    add_common_args(p)
    p.add_argument("--base", default=None, help="Job base name (auto-detect if omitted)")
    p.set_defaults(func=run_enrich)

    # --- post ---
    p = sub.add_parser("post", help="align + enrich + package ZIP.")
    add_common_args(p)
    p.add_argument("--audio", required=True, help="Path to audio file")
    p.add_argument("--base", default=None, help="Job base name (default: audio stem)")
    p.add_argument("--zip-name", default="007_enriched_with_timing.zip")
    p.add_argument("--audio-name", default=None)
    p.add_argument("--json-name", default="final.json")
    p.set_defaults(func=run_post)

    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()

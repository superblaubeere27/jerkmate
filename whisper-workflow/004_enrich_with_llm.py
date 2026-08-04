#!/usr/bin/env python3
"""
004_enrich_with_llm.py

Reads output-cuda-test/kap1-groups.jsonl line by line, sends the "text" field
of each line + the system prompt to Gemini with structured output (Pydantic
schema), and writes the original JSONL line enriched with LLM processing info
to an output JSONL file.

RESUMABLE: The script tracks already-processed lines by counting how many
lines already exist in the output file. If the output file has N lines,
processing resumes from input line N (0-indexed). Lines are written
one-by-one (flush after each write), so partial progress is never lost.

Environment variables:
  GEMINI_API_KEY  (required) — Your Google Gemini API key
  GEMINI_MODEL    (optional, default: gemini-3.1-flash-lite)
"""

import json
import os
import sys
import time
from pathlib import Path
from typing import List, Optional

from google import genai
from pydantic import BaseModel, Field, TypeAdapter, model_validator


# ---------------------------------------------------------------------------
# Pydantic models matching the system-prompt JSON schema
# ---------------------------------------------------------------------------

class SentencePart(BaseModel):
    """A single word or short idiom from the corrected sentence."""
    phrase: str = Field(
        description="Word or short idiom (MUST match substring in 'sentence' exactly)."
    )
    translation: str = Field(
        description="Deutsche Übersetzung in diesem Kontext."
    )
    role: str = Field(
        description="Grammatical analysis using concise abbreviations "
                    "(e.g., 'Gen. Sg. f.', 'Perf. 3rd Sg.')."
    )
    lemma: Optional[str] = Field(
        default=None,
        description="Include if the word is inflected/declined and the lemma differs from phrase. "
                    "Omit if the word is already in its lemma form."
    )
    lemTrans: Optional[str] = Field(
        default=None,
        description="Deutsche Übersetzung des Lemmas. Required when lemma is present."
    )
    context: Optional[str] = Field(
        default=None,
        description="Deutsche Erklärung zu Idiomen, Partikeln oder Bedeutungsnuancen. "
                    "NIEMALS ASR-Fehler erklären! Omit entirely for straightforward literal words."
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
    sentence: str = Field(
        description="Corrected and punctuated Russian sentence."
    )
    translation: str = Field(
        description="Deutsche Übersetzung des ganzen Satzes."
    )
    parts: List[SentencePart] = Field(
        description="Grammatical breakdown of every word/idiom in the sentence.",
    )


# TypeAdapter for the top-level JSON array
# (Gemini outputs a plain array, not a wrapped object)
SentenceArray = TypeAdapter(List[Sentence])


def sentence_array_schema() -> dict:
    """Build a plain JSON Schema for an array of Sentence objects.
    Gemini expects the schema to match the exact output shape (a JSON array).
    We inline the Sentence schema (removing the top-level title/description)
    and keep $defs for nested types like SentencePart.

    IMPORTANT: lemTrans is manually added to SentencePart's required list
    so Gemini MUST include the key in every part. The field is Optional[str]
    in Pydantic (allows null), but marking it required in the schema forces
    the model to provide it — it will use null when lemma is omitted,
    and a real string when lemma is present."""
    s = Sentence.model_json_schema()
    defs = s.get("$defs", {})
    # Add Sentence itself into $defs so the $ref in items resolves
    sentence_def = {k: v for k, v in s.items() if k != "$defs"}
    defs["Sentence"] = sentence_def
    # Force lemTrans and lemma into required so Gemini never skips them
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


# ---------------------------------------------------------------------------
# Paths & config
# ---------------------------------------------------------------------------

INPUT = Path("output-cuda-test/kap1-groups.jsonl")
OUTPUT = Path("output-cuda-test/kap1-enriched.jsonl")
SYSTEM_PROMPT_FILE = Path("system-prompt.txt")

API_KEY = os.environ.get("GEMINI_API_KEY", "")
MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
RETRIES = 5
RETRY_DELAY_SEC = 5


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_system_prompt(path: Path) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read().strip()


def load_input_lines(path: Path) -> list[str]:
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


def call_gemini_structured(client, system_prompt_text: str, user_text: str) -> str:
    """Send user_text to Gemini with system prompt + Pydantic schema,
    returns the raw JSON string from the model."""
    interaction = client.interactions.create(
        model=MODEL,
        input=user_text,
        system_instruction=system_prompt_text,
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": sentence_array_schema(),
        },
    )
    return interaction.output_text


def build_output_record(input_line: str, llm_text: str, validated: bool = False) -> dict:
    """Combine the original JSON line with LLM result.
    When validated, store parsed JSON objects directly (not a string).
    When not validated, store the raw text (or error message) as a string."""
    input_obj = json.loads(input_line)
    record: dict = {
        "input": input_obj,
        "llm": {
            "model": MODEL,
        },
    }
    if validated:
        # Store parsed JSON objects directly
        record["llm"]["output"] = json.loads(llm_text)
    else:
        # Error or unvalidated response — keep as raw string
        record["llm"]["raw_text"] = llm_text
    return record


def main():
    # --- Validate API key ---
    if not API_KEY:
        print("ERROR: GEMINI_API_KEY environment variable is not set.", file=sys.stderr)
        sys.exit(1)

    # --- Load system prompt ---
    if not SYSTEM_PROMPT_FILE.exists():
        print(f"ERROR: System prompt file not found: {SYSTEM_PROMPT_FILE}", file=sys.stderr)
        sys.exit(1)
    system_prompt_text = load_system_prompt(SYSTEM_PROMPT_FILE)

    # --- Load input ---
    if not INPUT.exists():
        print(f"ERROR: Input file not found: {INPUT}", file=sys.stderr)
        sys.exit(1)
    input_lines = load_input_lines(INPUT)
    total = len(input_lines)
    print(f"Loaded {total} lines from {INPUT}")

    # --- Determine resume point ---
    done_count = count_existing_output(OUTPUT)
    start_index = done_count

    if start_index > 0:
        print(f"Output file exists with {done_count} lines — resuming from line {start_index}/{total}")
    elif done_count == 0 and OUTPUT.exists():
        print("Output file exists but is empty — starting from beginning")
    else:
        print("Starting from the beginning")

    if start_index >= total:
        print("All lines already processed. Nothing to do.")
        return

    # --- Init Gemini client ---
    client = genai.Client(api_key=API_KEY)

    # --- Open output file for appending ---
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if start_index > 0 else "w"
    with open(OUTPUT, mode, encoding="utf-8") as out_f:
        for i in range(start_index, total):
            line = input_lines[i]
            text_obj = json.loads(line)
            user_text = text_obj.get("text", "")

            if not user_text.strip():
                print(f"  [{i+1}/{total}] SKIP (empty text)")
                record = build_output_record(line, "")
                out_f.write(json.dumps(record, ensure_ascii=False) + "\n")
                out_f.flush()
                continue

            # --- Call Gemini with structured output + retries ---
            last_error = None
            validated = False
            llm_text = ""

            for attempt in range(1, RETRIES + 1):
                try:
                    llm_text = call_gemini_structured(client, system_prompt_text, user_text)
                    # Validate the response against our Pydantic model
                    SentenceArray.validate_json(llm_text)
                    validated = True
                    last_error = None
                    break
                except Exception as exc:
                    last_error = exc
                    print(
                        f"  [{i+1}/{total}] Attempt {attempt}/{RETRIES} failed: {exc}",
                        flush=True,
                    )
                    if attempt < RETRIES:
                        time.sleep(RETRY_DELAY_SEC * attempt)

            word_count = len(user_text.split())
            preview = user_text[:80].replace("\n", " ")
            status = "OK" if validated else "PARSE_ERROR" if last_error else "ERROR"
            print(f"  [{i+1}/{total}] {status} ({word_count:3d} words) {preview}…")

            # Fallback: if all attempts failed but we got raw text, store it
            if not llm_text:
                llm_text = f"__LLM_ERROR__: {last_error}"

            record = build_output_record(line, llm_text, validated=validated)
            # Post-process: strip null lemma/lemTrans (model was forced to include
            # them by the schema, but we don't want "lemma": null in the output)
            if validated:
                for sent in record["llm"]["output"]:
                    for part in sent["parts"]:
                        if part.get("lemma") is None:
                            del part["lemma"]
                        if part.get("lemTrans") is None:
                            del part["lemTrans"]
            out_f.write(json.dumps(record, ensure_ascii=False) + "\n")
            out_f.flush()

    print(f"\nDone. Enriched JSONL written to {OUTPUT}")


if __name__ == "__main__":
    main()
"""
spaCy NLP pipeline wrapper.
Loaded once at startup; model size is configurable via CLI.
"""
from __future__ import annotations
from typing import Optional

import spacy
from spacy.language import Language

_nlp: Optional[Language] = None

MODEL_SIZES = ("sm", "md", "lg")


def load_model(size: str = "lg") -> None:
    global _nlp
    if size not in MODEL_SIZES:
        raise ValueError(f"Invalid model size '{size}'. Choose from: {MODEL_SIZES}")
    model_name = f"ru_core_news_{size}"
    print(f"[nlp] Loading spaCy model '{model_name}'...")
    _nlp = spacy.load(model_name)
    print(f"[nlp] Model loaded.")


def get_nlp() -> Language:
    if _nlp is None:
        raise RuntimeError("NLP model not loaded. Call load_model() first.")
    return _nlp


def _token_dict(token) -> dict:
    morph: dict[str, str] = token.morph.to_dict()
    return {
        "surface": token.text,
        "lemma": token.lemma_,
        "pos": token.pos_,
        "morph": morph,
        "dep": {
            "relation": token.dep_,
            "head_text": token.head.text,
            "head_index": token.head.i,
        },
        "span": {
            "start": token.idx,
            "end": token.idx + len(token.text),
        },
        "is_punct": token.is_punct,
        "is_space": token.is_space,
    }


def analyze_text(text: str) -> list[dict]:
    """
    Run spaCy over text and return a list of sentence dicts, each with:
      text, start, end, tokens (list of token dicts)
    """
    nlp = get_nlp()
    doc = nlp(text)
    sentences = []
    for sent in doc.sents:
        print(sent.text)
        sentences.append({
            "text": sent.text,
            "start": sent.start_char,
            "end": sent.end_char,
            "tokens": [_token_dict(t) for t in sent],
        })
    return sentences

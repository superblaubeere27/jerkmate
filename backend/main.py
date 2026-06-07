"""
FastAPI backend for Russian text analysis.

Usage:
  python -m backend.main                        # lg model, port 8000
  python -m backend.main --model sm             # small/fast model
  python -m backend.main --model md --port 9000 # custom port
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .db import ensure_indexes, lookup, open_db
from .models import (
    AnalyzeRequest, AnalyzeResponse, DepInfo, Sentence, Span, TokenAnalysis,
)
from .nlp import analyze_text, load_model

_ROOT = Path(__file__).parent.parent
_DB_PATH = _ROOT / "data" / "russian_vocab.sqlite"
_FRONTEND_DIR = _ROOT / "frontend"

_db_conn: Optional[sqlite3.Connection] = None


def _make_lifespan(model_size: str):
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        global _db_conn
        load_model(model_size)
        if not _DB_PATH.exists():
            raise RuntimeError(f"Database not found: {_DB_PATH}")
        ensure_indexes(_DB_PATH)   # idempotent; ~3 s on first run, instant after
        _db_conn = open_db(_DB_PATH)
        print(f"[db] Connected to {_DB_PATH}")
        yield
        if _db_conn:
            _db_conn.close()
    return lifespan


def create_app(model_size: str = "lg") -> FastAPI:
    app = FastAPI(
        title="Russian Text Analyzer",
        lifespan=_make_lifespan(model_size),
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.post("/analyze", response_model=AnalyzeResponse)
    async def analyze(request: AnalyzeRequest):
        if not request.text.strip():
            raise HTTPException(status_code=422, detail="Text must not be empty.")

        raw_sentences = analyze_text(request.text)

        def _build_token(tok: dict) -> TokenAnalysis:
            entry = None
            alternatives = []
            if not tok["is_punct"] and not tok["is_space"] and tok["pos"] not in ("PUNCT", "SPACE", "SYM", "X"):
                entry, alternatives = lookup(
                    _db_conn,
                    lemma=tok["lemma"],
                    surface=tok["surface"],
                    upos=tok["pos"],
                )
            dep_info = None
            if tok["dep"]:
                dep_info = DepInfo(
                    relation=tok["dep"]["relation"],
                    head_text=tok["dep"]["head_text"],
                    head_index=tok["dep"]["head_index"],
                )
            return TokenAnalysis(
                surface=tok["surface"],
                lemma=tok["lemma"] or None,
                pos=tok["pos"] or None,
                morph=tok["morph"],
                dep=dep_info,
                span=Span(start=tok["span"]["start"], end=tok["span"]["end"]),
                is_punct=tok["is_punct"],
                is_space=tok["is_space"],
                entry=entry,
                alternatives=alternatives,
            )

        sentences = [
            Sentence(
                text=sent["text"],
                start=sent["start"],
                end=sent["end"],
                tokens=[_build_token(t) for t in sent["tokens"]],
            )
            for sent in raw_sentences
        ]

        return AnalyzeResponse(sentences=sentences)

    if _FRONTEND_DIR.exists():
        app.mount("/", StaticFiles(directory=str(_FRONTEND_DIR), html=True), name="frontend")

    return app


def _peek_model_size() -> str:
    """Read --model from sys.argv without consuming it."""
    argv = sys.argv[1:]
    for i, arg in enumerate(argv):
        if arg == "--model" and i + 1 < len(argv):
            return argv[i + 1]
        if arg.startswith("--model="):
            return arg.split("=", 1)[1]
    return "lg"


# Module-level app instance (used by uvicorn when importing the module directly).
_app_instance = create_app(_peek_model_size())


def main() -> None:
    parser = argparse.ArgumentParser(description="Russian text analysis backend")
    parser.add_argument(
        "--model",
        choices=["sm", "md", "lg"],
        default="lg",
        help="spaCy Russian model size: sm (fast), md, lg (most accurate, default)",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host to bind to (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Port to listen on (default: 8000)",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable auto-reload (development mode)",
    )
    args = parser.parse_args()

    print(f"[main] Starting with model=ru_core_news_{args.model}, port={args.port}")

    uvicorn.run(
        "backend.main:_app_instance",
        host=args.host,
        port=args.port,
        reload=args.reload,
        factory=False,
    )


if __name__ == "__main__":
    main()

from __future__ import annotations
from typing import Optional
from pydantic import BaseModel


class Pronunciation(BaseModel):
    ipa: Optional[str] = None
    audio_ogg_url: Optional[str] = None
    audio_mp3_url: Optional[str] = None


class Example(BaseModel):
    text: Optional[str] = None
    roman: Optional[str] = None
    translation: Optional[str] = None
    english: Optional[str] = None
    literal_meaning: Optional[str] = None
    ref: Optional[str] = None


class Sense(BaseModel):
    sense_index: int
    gloss_text: Optional[str] = None
    tags: list[str] = []
    categories: list[str] = []
    topics: list[str] = []
    examples: list[Example] = []


class InflectedForm(BaseModel):
    form: str
    tags: list[str] = []


class InflectionTable(BaseModel):
    class_tags: list[str] = []
    rows: list[InflectedForm] = []


class Inflections(BaseModel):
    declension: Optional[InflectionTable] = None
    conjugation: Optional[InflectionTable] = None


class RelatedForm(BaseModel):
    form: str
    tags: list[str] = []


class Entry(BaseModel):
    source_id: str
    word: str
    pos: Optional[str] = None
    pos_group: Optional[str] = None
    pronunciations: list[Pronunciation] = []
    senses: list[Sense] = []
    inflections: Inflections = Inflections()
    related_forms: list[RelatedForm] = []


class DepInfo(BaseModel):
    relation: str
    head_text: str
    head_index: int


class Span(BaseModel):
    start: int
    end: int


class TokenAnalysis(BaseModel):
    surface: str
    lemma: Optional[str] = None
    pos: Optional[str] = None
    morph: dict[str, str] = {}
    dep: Optional[DepInfo] = None
    span: Span
    is_punct: bool = False
    is_space: bool = False
    entry: Optional[Entry] = None
    alternatives: list[Entry] = []


class Sentence(BaseModel):
    text: str
    start: int
    end: int
    tokens: list[TokenAnalysis]


class AnalyzeRequest(BaseModel):
    text: str


class AnalyzeResponse(BaseModel):
    sentences: list[Sentence]

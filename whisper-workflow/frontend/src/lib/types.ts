/**
 * Domain types for the language-learning helper.
 *
 * These describe the two worlds the app works with:
 *  - the raw annotation JSON that is parsed from the uploaded zip, and
 *  - the fully-processed sentence structures used for rendering.
 */

/* ---------------------------------------------------------------------------
 * Raw annotation types (what comes out of the JSON file)
 * ------------------------------------------------------------------------- */

/** A single word/phrase part inside a raw sentence annotation. */
export interface RawPart {
  phrase?: unknown;
  word_timing?: unknown;
  translation?: unknown;
  role?: unknown;
  lemma?: unknown;
  lemTrans?: unknown;
  lemmaTranslation?: unknown;
  lemma_translation?: unknown;
  context?: unknown;
}

/** A single raw sentence annotation, or an envelope that may contain sentences. */
export interface RawSentence {
  sentence?: unknown;
  translation?: unknown;
  parts?: RawPart[];
}

/** Loose shape of the top-level JSON (it has several accepted layouts). */
export interface AnnotationCandidate {
  llm?: { output?: unknown[] };
  output?: unknown[];
  sentence?: unknown;
  parts?: unknown[];
  sentences?: unknown[];
}

/* ---------------------------------------------------------------------------
 * Processed types (used by the UI)
 * ------------------------------------------------------------------------- */

/** A single visual token from the original sentence text. */
export interface DisplayToken {
  text: string;
  isWord: boolean;
  /** Index into `Sentence.words`; only present when `isWord` is true. */
  wordIndex?: number;
}

/** A word-level token, optionally aligned to an audio span. */
export interface Word {
  text: string;
  aligned: boolean;
  start: number | null;
  end: number | null;
  translation: string;
  role: string;
  lemma: string;
  lemmaTranslation: string;
  /** Index of the annotation part this word came from (if any). */
  partIndex?: number;
  /** Grouping index shared by words that belong to the same phrase. */
  phraseIndex: number;
}

/** A phrase: either one annotation part (possibly multi-word) or one unmatched word. */
export interface Phrase {
  phraseIndex: number;
  wordIndices: number[];
  text: string;
  translation: string;
  role: string;
  lemma: string;
  lemmaTranslation: string;
  multi: boolean;
  aligned: boolean;
  start: number | null;
  end: number | null;
}

/** A span inside a multi-word phrase visual group. */
export type PhraseSpan =
  | { t: 'text'; text: string }
  | { t: 'word'; wordIndex: number; phraseIndex: number };

/**
 * A unit used to render the sentence text:
 *  - `plain`  -> whitespace / punctuation
 *  - `word`   -> a single word
 *  - `phrase` -> a multi-word phrase rendered as one visual group
 */
export type DisplayGroup =
  | { kind: 'plain'; text: string }
  | { kind: 'word'; wordIndex: number; phraseIndex: number }
  | { kind: 'phrase'; phraseIndex: number; spans: PhraseSpan[] };

/** A fully processed sentence ready for rendering. */
export interface Sentence {
  index: number;
  text: string;
  translation: string;
  words: Word[];
  phrases: Phrase[];
  displayGroups: DisplayGroup[];
  tokens: DisplayToken[];
  start: number | null;
  end: number | null;
  /** Start of the trailing unaligned section after the last aligned word. */
  trailingStart: number | null;
}

/** A word that is currently hovered / active, plus the anchor point of the info popup. */
export interface ActiveWord {
  sentenceIndex: number;
  wordIndex: number;
  x: number;
  y: number;
}

/** The set of audio file extensions accepted inside the zip. */
export const AUDIO_EXTENSIONS = new Set(['mp3', 'wav', 'm4a', 'ogg', 'webm', 'flac']);

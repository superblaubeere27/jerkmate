/**
 * Parsing: turn the raw annotation JSON into the processed `Sentence`
 * structures the UI renders.
 *
 * The pipeline is:
 *   1. `expandPartWords`  -> flatten each annotation part into individual words
 *   2. `buildSentence`    -> tokenize the sentence text and align words to parts
 *   3. `parseAnnotation`  -> walk the JSON (several accepted layouts) and build all sentences
 */

import { isFiniteNumber, isWordToken, normalizeWord, partLemmaTranslation, tokenizeSentence } from './utils';
import type {
  AnnotationCandidate,
  DisplayGroup,
  DisplayToken,
  Phrase,
  PhraseSpan,
  RawPart,
  RawSentence,
  Sentence,
  Word,
} from './types';

/** A single word produced by expanding an annotation part. */
export interface PartWord {
  partIndex: number;
  sourcePhrase: string;
  text: string;
  norm: string;
  start: number | null;
  end: number | null;
  translation: string;
  role: string;
  lemma: string;
  lemmaTranslation: string;
}

/**
 * Flatten a list of annotation parts into one `PartWord` per word. Multi-word
 * parts are split on word boundaries; timing is taken from `word_timing` when
 * available, otherwise the whole part's span is reused for every word.
 */
export function expandPartWords(parts: RawPart[] | undefined): PartWord[] {
  const expanded: PartWord[] = [];

  (parts ?? []).forEach((part, partIndex) => {
    const split = String(part?.phrase ?? '').match(/[\p{L}\p{N}'’-]+/gu) ?? [];
    const phraseWords = split.length ? split : [String(part?.phrase ?? '').trim()].filter(Boolean);
    const timing = Array.isArray(part?.word_timing) ? part.word_timing : [];

    const firstStart = timing.length ? Number(timing[0]?.start) : null;
    const lastEnd = timing.length ? Number(timing[timing.length - 1]?.end) : null;

    for (let i = 0; i < phraseWords.length; i += 1) {
      const word = phraseWords[i];
      const t = timing[i];

      let start: number | null = null;
      let end: number | null = null;

      if (t && Number.isFinite(Number(t.start)) && Number.isFinite(Number(t.end))) {
        start = Number(t.start);
        end = Number(t.end);
      } else if (Number.isFinite(firstStart) && Number.isFinite(lastEnd)) {
        start = firstStart;
        end = lastEnd;
      }

      expanded.push({
        partIndex,
        sourcePhrase: String(part?.phrase ?? ''),
        text: word,
        norm: normalizeWord(word),
        start,
        end,
        translation: String(part?.translation ?? ''),
        role: String(part?.role ?? ''),
        lemma: String(part?.lemma ?? ''),
        lemmaTranslation: String(partLemmaTranslation(part) ?? ''),
      });
    }
  });

  return expanded;
}

/**
 * Try to match the next normalized word against the list of part words, looking
 * up to a few words ahead to tolerate small alignment drift. Returns the match
 * (if any) and the new pointer position.
 */
export function matchPartWord(
  partWords: PartWord[],
  pointer: number,
  targetNorm: string,
): { match: PartWord | null; pointer: number } {
  if (!targetNorm || pointer >= partWords.length) return { match: null, pointer };

  if (partWords[pointer]?.norm === targetNorm) {
    return { match: partWords[pointer], pointer: pointer + 1 };
  }

  for (let jump = 1; jump <= 3; jump += 1) {
    const idx = pointer + jump;
    if (idx < partWords.length && partWords[idx]?.norm === targetNorm) {
      return { match: partWords[idx], pointer: idx + 1 };
    }
  }

  return { match: null, pointer };
}

/** Build a fully processed `Sentence` from one raw annotation. */
export function buildSentence(rawSentence: RawSentence, sentenceIndex: number): Sentence {
  const tokens = tokenizeSentence(rawSentence?.sentence ?? '');
  const partWords = expandPartWords(rawSentence?.parts ?? []);

  let pointer = 0;
  const words: Word[] = [];
  const displayTokens: DisplayToken[] = [];

  for (const token of tokens) {
    if (!isWordToken(token)) {
      displayTokens.push({ text: token, isWord: false });
      continue;
    }

    const norm = normalizeWord(token);
    const { match, pointer: nextPointer } = matchPartWord(partWords, pointer, norm);
    pointer = nextPointer;

    // Resolve the aligned audio span (if any) into concrete numbers.
    let start: number | null = null;
    let end: number | null = null;
    if (match && isFiniteNumber(match.start) && isFiniteNumber(match.end) && match.end > match.start) {
      start = match.start;
      end = match.end;
    }
    const aligned = start !== null && end !== null;

    const wordIndex = words.length;
    words.push({
      text: token,
      aligned,
      start,
      end,
      translation: match?.translation ?? '',
      role: match?.role ?? '',
      lemma: match?.lemma ?? '',
      lemmaTranslation: match?.lemmaTranslation ?? '',
      partIndex: match?.partIndex,
      phraseIndex: -1, // placeholder; assigned below once all words are gathered
    });

    displayTokens.push({ text: token, isWord: true, wordIndex });
  }

  // Assign each word a phrase index: words from the same (multi-word) part share one.
  const partToPhrase = new Map<number, number>();
  let nextPhraseId = 0;
  for (const w of words) {
    if (w.partIndex !== undefined) {
      if (!partToPhrase.has(w.partIndex)) partToPhrase.set(w.partIndex, nextPhraseId++);
      w.phraseIndex = partToPhrase.get(w.partIndex)!;
    } else {
      w.phraseIndex = nextPhraseId++;
    }
  }

  // Group words into phrases (one phrase per part / unmatched word).
  const phraseMap = new Map<number, Phrase>();
  for (let wi = 0; wi < words.length; wi += 1) {
    const w = words[wi];
    if (!phraseMap.has(w.phraseIndex)) {
      phraseMap.set(w.phraseIndex, {
        phraseIndex: w.phraseIndex,
        wordIndices: [],
        text: '',
        translation: w.translation,
        role: w.role,
        lemma: w.lemma,
        lemmaTranslation: w.lemmaTranslation,
        multi: false,
        aligned: false,
        start: null,
        end: null,
      });
    }
    phraseMap.get(w.phraseIndex)!.wordIndices.push(wi);
  }

  const phrases: Phrase[] = [];
  for (const phrase of phraseMap.values()) {
    phrase.multi = phrase.wordIndices.length > 1;
    phrase.text = phrase.wordIndices.map((i) => words[i].text).join(' ');
    const alignedIn = phrase.wordIndices.map((i) => words[i]).filter((x) => x.aligned);
    phrase.aligned = alignedIn.length > 0;
    if (alignedIn.length) {
      phrase.start = Math.min(...alignedIn.map((x) => x.start!));
      phrase.end = Math.max(...alignedIn.map((x) => x.end!));
    }
    phrases.push(phrase);
  }

  // Build display groups: wrap each multi-word phrase into a single visual unit.
  const displayGroups: DisplayGroup[] = [];
  let gi = 0;
  const n = displayTokens.length;
  while (gi < n) {
    const token = displayTokens[gi];
    if (!token.isWord) {
      displayGroups.push({ kind: 'plain', text: token.text });
      gi += 1;
      continue;
    }
    const word = words[token.wordIndex!];
    const phrase = phraseMap.get(word.phraseIndex)!;
    if (!phrase?.multi) {
      displayGroups.push({ kind: 'word', wordIndex: token.wordIndex!, phraseIndex: word.phraseIndex });
      gi += 1;
      continue;
    }
    const spans: PhraseSpan[] = [];
    while (gi < n) {
      const t = displayTokens[gi];
      if (!t.isWord) {
        spans.push({ t: 'text', text: t.text });
        gi += 1;
        continue;
      }
      const w = words[t.wordIndex!];
      if (w.phraseIndex !== phrase.phraseIndex) break;
      spans.push({ t: 'word', wordIndex: t.wordIndex!, phraseIndex: w.phraseIndex });
      gi += 1;
      const wPhrase = phraseMap.get(w.phraseIndex);
      if (wPhrase && t.wordIndex === wPhrase.wordIndices[wPhrase.wordIndices.length - 1]) break;
    }
    displayGroups.push({ kind: 'phrase', phraseIndex: phrase.phraseIndex, spans });
  }

  const alignedWords = words.filter((w) => w.aligned);
  const start = alignedWords.length ? Math.min(...alignedWords.map((w) => w.start!)) : null;
  const end = alignedWords.length ? Math.max(...alignedWords.map((w) => w.end!)) : null;

  let lastAlignedWord = -1;
  for (let i = words.length - 1; i >= 0; i -= 1) {
    if (words[i].aligned) {
      lastAlignedWord = i;
      break;
    }
  }

  const trailingStart =
    lastAlignedWord >= 0 && lastAlignedWord < words.length - 1 ? words[lastAlignedWord].end : null;

  return {
    index: sentenceIndex,
    text: String(rawSentence?.sentence ?? ''),
    translation: String(rawSentence?.translation ?? ''),
    words,
    phrases,
    displayGroups,
    tokens: displayTokens,
    start,
    end,
    trailingStart,
  };
}

/**
 * Walk the parsed JSON and build all sentences. Accepts several layouts:
 *  - a top-level array of candidates
 *  - a single candidate object (optionally with a `.sentences` array)
 *  - each candidate may carry sentences under `.llm.output`, `.output`,
 *    or inline as a `{ sentence, parts }` object.
 */
export function parseAnnotation(jsonData: unknown): Sentence[] {
  const rawSentences: unknown[] = [];

  const pushOutput = (candidate: AnnotationCandidate | undefined | null): void => {
    if (!candidate) return;
    if (Array.isArray(candidate.llm?.output)) {
      for (const s of candidate.llm.output) rawSentences.push(s);
    } else if (Array.isArray(candidate.output)) {
      for (const s of candidate.output) rawSentences.push(s);
    } else if (candidate.sentence && Array.isArray(candidate.parts)) {
      rawSentences.push(candidate);
    }
  };

  if (Array.isArray(jsonData)) {
    for (const entry of jsonData) pushOutput(entry as AnnotationCandidate);
  } else {
    const root = jsonData as AnnotationCandidate | undefined;
    pushOutput(root);
    if (Array.isArray(root?.sentences)) {
      for (const s of root.sentences) pushOutput(s as AnnotationCandidate);
    }
  }

  return rawSentences.map((s, idx) => buildSentence(s as RawSentence, idx));
}

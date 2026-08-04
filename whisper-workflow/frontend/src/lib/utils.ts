/**
 * Small pure helpers shared across the app: formatting, text normalization
 * and tokenization. None of these touch the DOM or hold state.
 */

import type { RawPart } from './types';

/**
 * True when `value` is a finite number. Doubles as a TypeScript type guard so
 * callers can narrow `number | null` to `number` with a simple `if`.
 */
export function isFiniteNumber(value: unknown): value is number {
  return Number.isFinite(value);
}

/** Format a number of seconds as `MM:SS`. Returns `--:--` for null/non-finite input. */
export function formatTime(sec: number | null): string {
  if (!isFiniteNumber(sec)) return '--:--';
  const whole = Math.max(0, Math.floor(sec));
  const min = Math.floor(whole / 60);
  const s = whole % 60;
  return `${String(min).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

/**
 * Normalize a word for fuzzy matching: strip diacritics, lowercase, and drop
 * any character that is not a letter or a digit.
 */
export function normalizeWord(value: unknown): string {
  return String(value ?? '')
    .normalize('NFKD')
    .replace(/\p{M}/gu, '')
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, '');
}

/** True if the given token contains at least one letter or digit. */
export function isWordToken(token: string): boolean {
  return /[\p{L}\p{N}]/u.test(token);
}

/**
 * Split raw sentence text into tokens, keeping whitespace/punctuation as
 * separate tokens so the original text can be reconstructed exactly.
 */
export function tokenizeSentence(text: unknown): string[] {
  return String(text ?? '').match(/(\s+|[\p{L}\p{N}'’-]+|[^\s\p{L}\p{N}'’-]+)/gu) ?? [];
}

/**
 * Extract the lemma translation from a raw part, trying the several field
 * names that the annotation JSON has used over time.
 */
export function partLemmaTranslation(part: RawPart | undefined): string {
  const ctx =
    typeof part?.context === 'object' && part.context
      ? (part.context as Record<string, unknown>)
      : {};
  const candidate =
    part?.lemTrans ??
    part?.lemmaTranslation ??
    part?.lemma_translation ??
    ctx?.lemmaTranslation ??
    ctx?.lemma_translation;
  return typeof candidate === 'string' ? candidate : '';
}

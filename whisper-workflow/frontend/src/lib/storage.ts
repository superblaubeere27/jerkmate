/**
 * Persistence helpers backed by `localStorage`.
 *
 * All keys are namespaced by a session key (`audioName::jsonName`) so that the
 * playback position and bookmarks are remembered per loaded file pair.
 */

const STORAGE_PREFIX = 'language-helper';

/** Build the fully namespaced storage key for a given field name. */
function getStorageKey(sessionKey: string, name: string): string {
  return sessionKey ? `${STORAGE_PREFIX}:${name}:${sessionKey}` : '';
}

/** Restore a previously stored playback position onto the audio element. */
export function loadStoredPosition(sessionKey: string, audio: HTMLAudioElement): void {
  const key = getStorageKey(sessionKey, 'position');
  if (!key) return;
  const raw = localStorage.getItem(key);
  const value = Number(raw);
  if (Number.isFinite(value) && value >= 0) {
    audio.currentTime = value;
  }
}

/** Persist the current playback position (called roughly once per second). */
export function savePosition(sessionKey: string, currentTime: number): void {
  const key = getStorageKey(sessionKey, 'position');
  if (!key) return;
  localStorage.setItem(key, String(currentTime));
}

/** Load the saved bookmarks for this session, deduplicated and sorted. */
export function loadBookmarks(sessionKey: string): number[] {
  const key = getStorageKey(sessionKey, 'bookmarks');
  if (!key) return [];
  const raw = localStorage.getItem(key);
  try {
    const parsed = JSON.parse(raw ?? '[]');
    return Array.isArray(parsed)
      ? [...new Set(parsed.map((v) => Number(v)).filter((v) => Number.isFinite(v) && v >= 0))].sort(
          (a, b) => a - b,
        )
      : [];
  } catch {
    return [];
  }
}

/** Persist the current bookmarks for this session. */
export function saveBookmarks(sessionKey: string, bookmarks: number[]): void {
  const key = getStorageKey(sessionKey, 'bookmarks');
  if (!key) return;
  localStorage.setItem(key, JSON.stringify(bookmarks));
}

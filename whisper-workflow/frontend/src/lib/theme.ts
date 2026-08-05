/**
 * Dark / light theme management.
 *
 * The theme is a tri-state preference: 'light' | 'dark' | 'system'.
 *  - It defaults to 'system': the app follows the OS `prefers-color-scheme`
 *    setting, so dark mode is automatically enabled for users who prefer it.
 *  - The choice is persisted in localStorage so it is remembered across
 *    reloads.
 *
 * We always write a concrete `data-theme="light"|"dark"` attribute on <html>
 * (resolving 'system' to the current OS preference), so the stylesheet only
 * needs to define two palettes. In 'system' mode we also listen for OS theme
 * changes and re-apply them live.
 */

const THEME_KEY = 'language-helper:theme';

export type Theme = 'light' | 'dark' | 'system';
type ResolvedTheme = 'light' | 'dark';

/** Restore the stored preference ('system' when nothing has been chosen yet). */
export function getStoredTheme(): Theme {
  const raw = localStorage.getItem(THEME_KEY);
  return raw === 'light' || raw === 'dark' || raw === 'system' ? raw : 'system';
}

function systemPrefersDark(): boolean {
  return typeof window !== 'undefined' && !!window.matchMedia
    ? window.matchMedia('(prefers-color-scheme: dark)').matches
    : false;
}

function resolve(theme: Theme): ResolvedTheme {
  return theme === 'system' ? (systemPrefersDark() ? 'dark' : 'light') : theme;
}

function applyTheme(resolved: ResolvedTheme) {
  document.documentElement.setAttribute('data-theme', resolved);
}

/**
 * Apply the stored theme immediately and start following OS changes.
 * Called once from `src/main.ts` before the app mounts. (An inline script in
 * `index.html` already applies the theme even earlier to avoid a flash.)
 */
export function initTheme(): Theme {
  const theme = getStoredTheme();
  applyTheme(resolve(theme));

  window
    .matchMedia('(prefers-color-scheme: dark)')
    .addEventListener('change', () => {
      // Only track the OS while the user hasn't pinned a specific theme.
      if (getStoredTheme() === 'system') applyTheme(resolve('system'));
    });

  return theme;
}

/** Persist a new preference and apply it immediately. */
export function setTheme(theme: Theme) {
  localStorage.setItem(THEME_KEY, theme);
  applyTheme(resolve(theme));
}

/** Cycle light -> dark -> system -> light. */
export function nextTheme(theme: Theme): Theme {
  return theme === 'light' ? 'dark' : theme === 'dark' ? 'system' : 'light';
}

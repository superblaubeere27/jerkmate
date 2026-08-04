# Language Learning Helper (Svelte + Vite + TypeScript)

A small tool for language learners: load a zip containing an audio file and a
word-aligned annotation JSON, then hover words to play the aligned audio and
reveal lemma / role / translation information.

## Run locally

```bash
cd frontend
npm install
npm run dev
```

Then open the local URL from Vite (usually `http://localhost:5173`).

## Build

```bash
npm run build
npm run preview
```

## Type-check

```bash
npm run check
```

Runs `svelte-check` against `tsconfig.json` to validate both the Svelte
components and the TypeScript modules.

## Project structure

```
src/
  main.ts                    Entry point (mounts the app into #app)
  app.css                    Global stylesheet (imported from main.ts)
  App.svelte                 Root component: wiring, state and layout
  components/
    Timeline.svelte          Sticky playback bar (play, seek, markers, bookmarks)
    InfoPopup.svelte         Floating phrase/lemma/role/translation table
  lib/
    types.ts                 Domain types (raw annotation vs. processed sentences)
    parse.ts                 Turn annotation JSON into Sentence[] (parsing pipeline)
    audio.ts                 AudioPlayer controller (play/pause/seek/segment auto-stop)
    storage.ts               localStorage persistence for position + bookmarks
    utils.ts                 Small helpers (formatTime, normalization, type guards)
```

The domain logic lives in `src/lib/*.ts`; presentational pieces are split into
`src/components/*.svelte`. The root `App.svelte` owns the top-level UI state
and the sentence-list interaction.

## Usage

1. Prepare one zip containing:
   - one audio file (`.mp3`, `.wav`, `.m4a`, `.ogg`, `.webm`, or `.flac`)
   - one annotation/alignment JSON (like `007_enriched_with_timing.json`)
2. Open the zip from the file picker.
3. Hover words to play aligned audio and see the word-info table.
4. Press `S` to reveal lemma info for the active word, press `S` quickly again
   for full row info. Press `D` to repeat the current word.
5. Use timeline markers/bookmarks to jump around.
6. Bookmark a specific sentence with the 🔖 button in its row, or add a bookmark
   at the current playhead with `+ bookmark` in the timeline.
7. Clicking a bookmark seeks to that time, scrolls the corresponding sentence
   into view, and briefly highlights it.
8. Sentences with unaligned text show a `⟫` "read to end" button — including
   sentences that have no word-level alignment at all.

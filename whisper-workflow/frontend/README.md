# Language Learning Helper (Svelte + Vite)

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

## Usage

1. Prepare one zip containing:
   - one audio file (`.mp3`, `.wav`, `.m4a`, `.ogg`, `.webm`, or `.flac`)
   - one annotation/alignment JSON (like `007_enriched_with_timing.json`)
2. Open the zip from the file picker.
3. Hover words to play aligned audio and see the word-info table.
4. Press `S` to reveal lemma info for the active word, press `S` quickly again for full row info.
5. Use timeline markers/bookmarks to jump around.

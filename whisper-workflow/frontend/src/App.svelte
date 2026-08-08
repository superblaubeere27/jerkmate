<!--
  Language Learning Helper — main component.

  Responsibilities:
   - Load a zip (audio + annotation JSON) and parse it into `Sentence[]`.
   - Render the sentence list, timeline and bookmarks.
   - Show an info popup for the hovered word (lemma / role / translation),
     revealed progressively with the S / D keyboard shortcuts.

  All domain logic (parsing, audio playback, persistence, small utils) lives in
  `src/lib/*.ts`; this component wires it together and owns the UI state.
-->
<script lang="ts">
  import JSZip from 'jszip';
  import { onDestroy, onMount } from 'svelte';

  import { AudioPlayer } from './lib/audio';
  import { parseAnnotation } from './lib/parse';
  import {
    loadBookmarks,
    loadStoredPosition,
    saveBookmarks,
    savePosition,
  } from './lib/storage';
  import { getStoredTheme, nextTheme, setTheme, type Theme } from './lib/theme';
  import { AUDIO_EXTENSIONS } from './lib/types';
  import { formatTime, isFiniteNumber } from './lib/utils';
  import type { ActiveWord, Sentence } from './lib/types';

  import InfoPopup from './components/InfoPopup.svelte';
  import Timeline from './components/Timeline.svelte';

  /* -------------------------------------------------------------------------
   * Configuration constants
   * ---------------------------------------------------------------------- */

  const HOVER_PLAY_DELAY_MS = 90; // hover must be held this long before word audio plays
  const POPUP_MARGIN = 12;
  const POPUP_GAP = 10;
  const POPUP_HIDE_DELAY_MS = 180; // grace period before hiding the popup after mouse leave
  const DOUBLE_PRESS_WINDOW_MS = 450; // max gap between two S presses to count as "double"

  /* -------------------------------------------------------------------------
   * State
   * ---------------------------------------------------------------------- */

  // Loading
  let loading = false;
  let loadError = '';

  // Loaded assets
  let audioUrl = '';
  let audioName = '';
  let jsonName = '';
  let sessionKey = '';

  // Parsed data
  let sentences: Sentence[] = [];

  // Audio / playback display state (updated from native <audio> events)
  let currentTime = 0;
  let duration = 0;
  let isAudioPlaying = false;
  let lastStoredSecond = -1;

  // The audio element (bound via `bind:this`) and its lazy controller
  let audioEl: HTMLAudioElement | null = null;
  let player: AudioPlayer | null = null;

  // Bookmarks
  let bookmarks: number[] = [];

  // Sentence-list scroll / highlight (used when focusing a bookmark)
  let sentenceRowEls: Array<HTMLElement | null> = [];
  let flashSentence: number | null = null;
  // Sentence currently targeted by the seek bar (so dragging only re-focuses
  // when the playhead crosses into a different sentence).
  let lastSeekSentence = -1;

  // Info popup state
  let activeWord: ActiveWord | null = null;
  let activeTranslation: number | null = null;
  // Whether the translation popup should render to the right of its button
  // (used when there is not enough room to the left).
  let translationPopRight = false;

  // Word "reveal" level per phrase (0 = hidden, 1 = lemma, 2 = full row)
  let revealState: Record<string, number> = {};
  let lastSPressAt = 0;
  let lastSPressKey = '';

  // Viewport
  let viewportWidth = 1200;
  let viewportHeight = 800;

  // Theme preference ('light' | 'dark' | 'system'), persisted in localStorage.
  let theme: Theme = getStoredTheme();

  function cycleTheme() {
    theme = nextTheme(theme);
    setTheme(theme);
  }

  // Hover / popup timers
  let hoverPlayTimer: ReturnType<typeof setTimeout> | null = null;
  let pendingHover: string | null = null;
  let hidePopupTimer: ReturnType<typeof setTimeout> | null = null;

  /* -------------------------------------------------------------------------
   * Derived popup geometry (reacts to activeWord / viewport)
   * ---------------------------------------------------------------------- */

  $: activeSentence = activeWord ? sentences[activeWord.sentenceIndex] : null;
  $: popupWidth = Math.min(820, viewportWidth * 0.92);
  $: maxPopupLeft = Math.max(POPUP_MARGIN, viewportWidth - popupWidth - POPUP_MARGIN);
  $: popupLeft = activeWord
    ? Math.max(POPUP_MARGIN, Math.min(maxPopupLeft, activeWord.x - popupWidth / 2))
    : POPUP_MARGIN;
  $: popupCeiling = activeWord
    ? Math.max(96, activeWord.y - POPUP_GAP - POPUP_MARGIN)
    : Math.min(360, viewportHeight * 0.58);
  $: effectivePopupMaxHeight = popupCeiling;
  $: rawPopupBottom = activeWord ? viewportHeight - activeWord.y + POPUP_GAP : POPUP_MARGIN;
  $: popupBottom = Math.max(POPUP_MARGIN, Math.min(viewportHeight - POPUP_MARGIN, rawPopupBottom));
  $: infoPopStyle = `left:${popupLeft}px; bottom:${popupBottom}px; max-height:${effectivePopupMaxHeight}px;`;

  /* -------------------------------------------------------------------------
   * Audio helpers
   * ---------------------------------------------------------------------- */

  /** Lazily create (and cache) the audio controller for the bound element. */
  function audioPlayer(): AudioPlayer | null {
    if (!audioEl) return null;
    if (!player || player.element !== audioEl) player = new AudioPlayer(audioEl);
    return player;
  }

  /** Stop the current word-segment auto-stop, if any. */
  function cancelPendingStop() {
    audioPlayer()?.stopNow();
  }

  /* -------------------------------------------------------------------------
   * Zip loading
   * ---------------------------------------------------------------------- */

  /** Pick the first JSON in the zip that parses to at least one sentence. */
  async function chooseJsonFromZip(files: JSZip.JSZipObject[]) {
    const jsonCandidates = files.filter((f) => f.name.toLowerCase().endsWith('.json'));
    for (const candidate of jsonCandidates) {
      try {
        const txt = await candidate.async('text');
        const parsed = JSON.parse(txt);
        const parsedSentences = parseAnnotation(parsed);
        if (parsedSentences.length > 0) {
          return { file: candidate, parsed, sentences: parsedSentences };
        }
      } catch {
        // Try the next candidate.
      }
    }
    return null;
  }

  async function loadZipFile(zipFile: File) {
    loading = true;
    resetLoadedState();

    try {
      const buffer = await zipFile.arrayBuffer();
      const zip = await JSZip.loadAsync(buffer);
      const files = Object.values(zip.files).filter((f) => !f.dir);

      const audioEntry = files.find((f) => {
        const ext = f.name.split('.').pop()?.toLowerCase() ?? '';
        return AUDIO_EXTENSIONS.has(ext);
      });

      if (!audioEntry) {
        throw new Error('No audio file found in zip (expected mp3/wav/m4a/ogg/webm/flac).');
      }

      const jsonChoice = await chooseJsonFromZip(files);
      if (!jsonChoice) {
        throw new Error('No supported annotation JSON found in zip.');
      }

      const audioBlob = await audioEntry.async('blob');
      if (audioUrl) URL.revokeObjectURL(audioUrl);
      audioUrl = URL.createObjectURL(audioBlob);
      audioName = audioEntry.name;
      jsonName = jsonChoice.file.name;
      sessionKey = `${audioName}::${jsonName}`;

      sentences = jsonChoice.sentences;
      // Restore bookmarks saved for this exact file pair.
      bookmarks = loadBookmarks(sessionKey);
      revealState = {};
    } catch (err) {
      loadError = err instanceof Error ? err.message : 'Failed to load zip file.';
    } finally {
      loading = false;
    }
  }

  async function onZipChange(event: Event) {
    const file = (event.currentTarget as HTMLInputElement | null)?.files?.[0];
    if (!file) return;
    await loadZipFile(file);
  }

  /** Clear all state that must not survive a new file being loaded. */
  function resetLoadedState() {
    loadError = '';
    sentences = [];
    bookmarks = [];
    revealState = {};
    activeWord = null;
    activeTranslation = null;
    translationPopRight = false;
    flashSentence = null;
    lastSeekSentence = -1;
    sentenceRowEls = [];
    cancelPendingStop();
    cancelPendingHoverPlay();
    clearPopupHideTimer();
    isAudioPlaying = false;
    currentTime = 0;
    duration = 0;
  }

  /* -------------------------------------------------------------------------
   * Audio element event handlers
   * ---------------------------------------------------------------------- */

  function onAudioMetadata() {
    const el = audioEl;
    duration = el && isFiniteNumber(el.duration) ? el.duration : 0;
    lastStoredSecond = -1;
    if (el) loadStoredPosition(sessionKey, el);
  }

  function onAudioTimeUpdate() {
    if (!audioEl) return;
    currentTime = audioEl.currentTime;
    audioPlayer()?.handleTimeUpdate();

    const sec = Math.floor(currentTime);
    if (sec !== lastStoredSecond) {
      lastStoredSecond = sec;
      savePosition(sessionKey, currentTime);
    }
  }

  function onAudioPlay() {
    isAudioPlaying = true;
  }

  function onAudioPause() {
    isAudioPlaying = false;
    cancelPendingStop();
  }

  function onAudioEnded() {
    isAudioPlaying = false;
    cancelPendingStop();
  }

  function togglePlayback() {
    audioPlayer()?.togglePlayback();
  }

  function seekTo(value: number) {
    const p = audioPlayer();
    if (!p) return;
    p.seekTo(value);
    currentTime = p.currentTime;
    savePosition(sessionKey, p.currentTime);
  }

  /**
   * Does the sentence have unaligned text that cannot be played by hovering a
   * word? True when there is (a) trailing text after the last aligned word, or
   * (b) no aligned words at all (the whole sentence is unaligned).
   */
  function sentenceHasTail(sentenceIndex: number) {
    const sentence = sentences[sentenceIndex];
    if (!sentence) return false;
    if (isFiniteNumber(sentence.trailingStart)) return true;
    const hasAlignedWord = sentence.words.some((w) => w.aligned);
    return !hasAlignedWord && sentence.text.trim().length > 0;
  }

  /** Start time of the next aligned sentence after `sentenceIndex` (or fallback). */
  function nextSentenceStart(sentenceIndex: number, fallback: number): number {
    for (let i = sentenceIndex + 1; i < sentences.length; i += 1) {
      const nextStart = sentences[i].start;
      if (isFiniteNumber(nextStart)) return nextStart;
    }
    return fallback;
  }

  /** Audio end time of the nearest aligned sentence before `sentenceIndex` (or 0). */
  function previousSentenceEnd(sentenceIndex: number): number {
    for (let i = sentenceIndex - 1; i >= 0; i -= 1) {
      const s = sentences[i];
      if (isFiniteNumber(s.end)) return s.end;
      if (isFiniteNumber(s.trailingStart)) return s.trailingStart;
    }
    return 0;
  }

  /**
   * Find the audio span covering a sentence's unaligned "read to end" section.
   * For a sentence with aligned words this is the trailing tail; for an entirely
   * unaligned sentence it is the gap between the surrounding aligned audio.
   */
  function sentenceTailSegment(sentenceIndex: number): { start: number; end: number } | null {
    const sentence = sentences[sentenceIndex];
    if (!sentence) return null;

    if (isFiniteNumber(sentence.trailingStart)) {
      const end = nextSentenceStart(sentenceIndex, duration);
      return { start: sentence.trailingStart, end: Math.max(end, sentence.trailingStart + 0.2) };
    }

    const start = previousSentenceEnd(sentenceIndex);
    const end = nextSentenceStart(sentenceIndex, duration);
    return { start, end: Math.max(end, start + 0.2) };
  }

  function playSentenceTail(sentenceIndex: number) {
    const seg = sentenceTailSegment(sentenceIndex);
    if (!seg) return;
    audioPlayer()?.playSegment(seg.start, seg.end);
  }

  /* -------------------------------------------------------------------------
   * Hover / popup timers
   * ---------------------------------------------------------------------- */

  function cancelPendingHoverPlay() {
    pendingHover = null;
    if (hoverPlayTimer) {
      clearTimeout(hoverPlayTimer);
      hoverPlayTimer = null;
    }
  }

  function clearPopupHideTimer() {
    if (!hidePopupTimer) return;
    clearTimeout(hidePopupTimer);
    hidePopupTimer = null;
  }

  function hideWordPopup() {
    cancelPendingHoverPlay();
    clearPopupHideTimer();
    activeWord = null;
  }

  /** Hide the popup shortly after the mouse leaves a word (grace period). */
  function requestHideWordPopup() {
    cancelPendingHoverPlay();
    clearPopupHideTimer();

    hidePopupTimer = setTimeout(() => {
      hidePopupTimer = null;
      activeWord = null;
    }, POPUP_HIDE_DELAY_MS);
  }

  /** Queue playback of a word's aligned segment, but only if the hover holds. */
  function scheduleHoverPlay(sentenceIndex: number, wordIndex: number) {
    const sentence = sentences[sentenceIndex];
    const word = sentence?.words?.[wordIndex];
    if (!word || !word.aligned) return;

    pendingHover = `${sentenceIndex}:${wordIndex}`;
    if (hoverPlayTimer) {
      clearTimeout(hoverPlayTimer);
      hoverPlayTimer = null;
    }

    hoverPlayTimer = setTimeout(() => {
      if (pendingHover !== `${sentenceIndex}:${wordIndex}`) return;
      audioPlayer()?.playSegment(word.start!, word.end!);
      hoverPlayTimer = null;
    }, HOVER_PLAY_DELAY_MS);
  }

  function hoverWord(sentenceIndex: number, wordIndex: number, event: MouseEvent) {
    if (event.buttons === 1) return;
    if (window.getSelection()?.type === 'Range') return;

    const sentence = sentences[sentenceIndex];
    const word = sentence?.words?.[wordIndex];
    if (!word) {
      requestHideWordPopup();
      return;
    }

    clearPopupHideTimer();

    const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
    const x = rect.left + rect.width / 2;
    const y = rect.top;

    activeWord = { sentenceIndex, wordIndex, x, y };

    if (word.aligned) {
      scheduleHoverPlay(sentenceIndex, wordIndex);
    } else {
      cancelPendingHoverPlay();
    }
  }

  function clearSentenceHover(sentenceIndex: number) {
    cancelPendingHoverPlay();
    requestHideWordPopup();
    if (activeTranslation === sentenceIndex) {
      activeTranslation = null;
    }
  }

  /* -------------------------------------------------------------------------
   * Word reveal (S / D keyboard interaction)
   * ---------------------------------------------------------------------- */

  function phraseRevealKey(sentenceIndex: number, phraseIndex: number) {
    return `${sentenceIndex}:${phraseIndex}`;
  }

  function revealLevel(sentenceIndex: number, phraseIndex: number, state: Record<string, number>) {
    return state[phraseRevealKey(sentenceIndex, phraseIndex)] ?? 0;
  }

  function setRevealLevel(sentenceIndex: number, phraseIndex: number, level: number) {
    const key = phraseRevealKey(sentenceIndex, phraseIndex);
    const current = revealState[key] ?? 0;
    revealState = { ...revealState, [key]: Math.max(current, level) };
  }

  function repeatCurrentWord() {
    if (!activeWord || !activeSentence) return;
    const word = activeSentence.words[activeWord.wordIndex];
    if (!word?.aligned) return;
    audioPlayer()?.playSegment(word.start!, word.end!);
  }

  /**
   * Run the shared S / D action (also used by the mouse side buttons).
   * `action` is the normalized key: 's' reveals a word level, 'd' repeats it.
   */
  function handleAction(action: 's' | 'd') {
    if (!activeWord || !activeSentence) return;

    if (action === 'd') {
      repeatCurrentWord();
      return;
    }

    const sentenceIndex = activeWord.sentenceIndex;
    const wordIndex = activeWord.wordIndex;
    const word = activeSentence.words[wordIndex];
    if (!word) return;

    const revealKey = phraseRevealKey(sentenceIndex, word.phraseIndex);
    const now = Date.now();
    const isDouble = lastSPressKey === revealKey && now - lastSPressAt < DOUBLE_PRESS_WINDOW_MS;

    const missingLemmaInfo = !word.lemma || !word.lemmaTranslation;

    if (isDouble || missingLemmaInfo) {
      setRevealLevel(sentenceIndex, word.phraseIndex, 2);
    } else {
      setRevealLevel(sentenceIndex, word.phraseIndex, 1);
    }

    lastSPressAt = now;
    lastSPressKey = revealKey;
  }

  function onKeyDown(event: KeyboardEvent) {
    // Some mice map their side buttons at the OS/driver level to Alt+Left /
    // Alt+Right (the browser back / forward shortcut). No mouse button event
    // reaches us then, so intercept the keydown: treat Alt+Right as the front
    // button (S) and Alt+Left as the back button (D), and block the nav.
    if (event.altKey && !event.ctrlKey && !event.metaKey) {
      if (event.key === 'ArrowLeft') {
        event.preventDefault();
        handleAction('d');
        return;
      }
      if (event.key === 'ArrowRight') {
        event.preventDefault();
        handleAction('s');
        return;
      }
    }

    const key = event.key.toLowerCase();
    // Accept the Latin S/D plus the Cyrillic 'с' (U+0441, like S) and
    // 'д' (U+0434, like D) so the shortcuts work on a Russian layout too.
    const isS = key === 's' || key === '\u0441';
    const isD = key === 'd' || key === '\u0434';
    if (!isS && !isD) return;

    event.preventDefault();
    handleAction(isD ? 'd' : 's');
  }

  /** True when the event is a back/forward side-button (mouse or pointer). */
  function isSideButton(button: number) {
    return button === 3 || button === 4;
  }

  /**
   * Left-side mouse buttons: the front (forward) button acts as S and the back
   * button acts as D. In the DOM spec button 4 is the "forward" side button (the
   * front thumb button) and button 3 is the "back" side button (the rear thumb
   * button) on a normal right-handed mouse.
   */
  function onMouseDown(event: MouseEvent) {
    if (event.button === 4) {
      event.preventDefault();
      handleAction('s');
    } else if (event.button === 3) {
      event.preventDefault();
      handleAction('d');
    }
  }

  /** Swallow navigation on release/click of the side buttons (no action here). */
  function onMouseUp(event: MouseEvent) {
    if (isSideButton(event.button)) event.preventDefault();
  }

  /**
   * Some browsers run back/forward navigation as the default action of the
   * `auxclick` event (fired for any non-primary button), so block it there too.
   */
  function onAuxClick(event: MouseEvent) {
    if (isSideButton(event.button)) event.preventDefault();
  }

  // Pointer events accompany the same physical presses; a few browsers only
  // honor preventDefault on them, so guard those as well (no action here).
  function onPointerDown(event: PointerEvent) {
    if (isSideButton(event.button)) event.preventDefault();
  }

  function onPointerUp(event: PointerEvent) {
    if (isSideButton(event.button)) event.preventDefault();
  }

  /* -------------------------------------------------------------------------
   * Word / phrase CSS classes
   * ---------------------------------------------------------------------- */

  // NOTE: these helpers take `reveal` / `active` explicitly rather than reading
  // the component state directly. In legacy Svelte, a template expression only
  // re-runs when a variable it references *syntactically* changes; reads inside
  // a helper function are not tracked. Passing the state in from the template
  // makes the word highlighting update immediately on reveal.

  function baseWordClass(
    sentenceIndex: number,
    wordIndex: number,
    word: Sentence['words'][number],
    active: ActiveWord | null,
  ) {
    const isActive = active?.sentenceIndex === sentenceIndex && active?.wordIndex === wordIndex;
    return ['word', word.aligned ? 'aligned' : 'unaligned', isActive ? 'active' : '']
      .filter(Boolean)
      .join(' ');
  }

  function wordClass(
    sentenceIndex: number,
    wordIndex: number,
    word: Sentence['words'][number],
    reveal: Record<string, number>,
    active: ActiveWord | null,
  ) {
    const level = revealLevel(sentenceIndex, word.phraseIndex, reveal);
    return [
      baseWordClass(sentenceIndex, wordIndex, word, active),
      level === 1 ? 'revealed-orange' : '',
      level >= 2 ? 'revealed-red' : '',
    ]
      .filter(Boolean)
      .join(' ');
  }

  function phraseClass(
    sentenceIndex: number,
    phraseIndex: number,
    reveal: Record<string, number>,
  ) {
    const level = revealLevel(sentenceIndex, phraseIndex, reveal);
    return ['phrase', level === 1 ? 'revealed-orange' : '', level >= 2 ? 'revealed-red' : '']
      .filter(Boolean)
      .join(' ');
  }

  /* -------------------------------------------------------------------------
   * Bookmarks & timeline
   * ---------------------------------------------------------------------- */

  function addBookmark() {
    const p = audioPlayer();
    if (!p) return;
    const t = Number(p.currentTime.toFixed(2));
    bookmarks = [...new Set([...bookmarks, t])].sort((a, b) => a - b);
    saveBookmarks(sessionKey, bookmarks);
  }

  function removeBookmark(t: number) {
    bookmarks = bookmarks.filter((b) => b !== t);
    saveBookmarks(sessionKey, bookmarks);
  }

  /** Bookmark a specific sentence by adding its start time. */
  function addSentenceBookmark(sentence: Sentence) {
    if (!isFiniteNumber(sentence.start)) return;
    const t = Number(sentence.start.toFixed(2));
    bookmarks = [...new Set([...bookmarks, t])].sort((a, b) => a - b);
    saveBookmarks(sessionKey, bookmarks);
  }

  /** Find the sentence whose aligned span contains `t` (or the closest one before it). */
  function sentenceForTime(t: number): number {
    let best = -1;
    for (let i = 0; i < sentences.length; i += 1) {
      const s = sentences[i];
      if (isFiniteNumber(s.start) && isFiniteNumber(s.end) && t >= s.start && t <= s.end) return i;
      if (isFiniteNumber(s.start) && s.start <= t) best = i;
    }
    return best;
  }

  /** Scroll a sentence row into view and highlight it briefly. */
  function focusSentence(index: number) {
    if (index < 0 || index >= sentences.length) return;
    sentenceRowEls[index]?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    // Toggle the highlight class so re-clicking the same bookmark replays the animation.
    flashSentence = null;
    requestAnimationFrame(() => {
      flashSentence = index;
    });
  }

  /** Seek to a bookmark time and scroll to / highlight the sentence at that location. */
  function focusBookmark(t: number) {
    seekTo(t);
    focusSentence(sentenceForTime(t));
  }

  /**
   * Handle a seek from the timeline (seek bar). Like clicking a bookmark, this
   * also scrolls to and highlights the sentence at the target time. Dragging is
   * deduplicated so we only re-focus when the playhead crosses into a different
   * sentence.
   */
  function handleSeek(value: number) {
    seekTo(value);
    const idx = sentenceForTime(value);
    if (idx !== lastSeekSentence) {
      lastSeekSentence = idx;
      focusSentence(idx);
    }
  }

  function toggleTranslation(sentenceIndex: number, show: boolean) {
    activeTranslation = show ? sentenceIndex : null;
  }

  /* -------------------------------------------------------------------------
   * Lifecycle
   * ---------------------------------------------------------------------- */

  onMount(() => {
    viewportWidth = window.innerWidth;
    viewportHeight = window.innerHeight;

    const onResize = () => {
      viewportWidth = window.innerWidth;
      viewportHeight = window.innerHeight;
    };

    // Listen in the capture phase so we run before the browser commits the
    // side-button navigation, and cover every event that may carry it.
    const capture = true;
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('mousedown', onMouseDown, capture);
    window.addEventListener('mouseup', onMouseUp, capture);
    window.addEventListener('auxclick', onAuxClick, capture);
    window.addEventListener('pointerdown', onPointerDown, capture);
    window.addEventListener('pointerup', onPointerUp, capture);
    window.addEventListener('resize', onResize);

    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('mousedown', onMouseDown, capture);
      window.removeEventListener('mouseup', onMouseUp, capture);
      window.removeEventListener('auxclick', onAuxClick, capture);
      window.removeEventListener('pointerdown', onPointerDown, capture);
      window.removeEventListener('pointerup', onPointerUp, capture);
      window.removeEventListener('resize', onResize);
    };
  });

  onDestroy(() => {
    cancelPendingHoverPlay();
    clearPopupHideTimer();
    cancelPendingStop();
    if (audioUrl) URL.revokeObjectURL(audioUrl);
  });
</script>

<main class="app">
  <section class="loader card" class:hero={sentences.length === 0}>
    {#if sentences.length === 0}
      <h1 class="brand">Жеркмэйт</h1>
    {:else}
      <div class="appbar-brand">Жеркмэйт</div>
    {/if}

    <label class="dropzone" class:hero-drop={sentences.length === 0}>
      <input type="file" accept=".zip" on:change={onZipChange} />
      {#if sentences.length === 0}
        <span class="dropzone-icon">
          <svg
            viewBox="0 0 24 24"
            width="22"
            height="22"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
            <path d="M7 8l5-5 5 5" />
            <path d="M12 3v12" />
          </svg>
        </span>
        <span class="dropzone-title">Open your zip file</span>
        <span class="dropzone-sub">Audio + annotation JSON</span>
      {:else}
        <span class="dropzone-inline">
          <svg
            viewBox="0 0 24 24"
            width="16"
            height="16"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
            <path d="M7 8l5-5 5 5" />
            <path d="M12 3v12" />
          </svg>
          Open a different zip
        </span>
      {/if}
    </label>

    {#if loading}
      <p class="hint">Loading zip…</p>
    {/if}
    {#if loadError}
      <p class="error">{loadError}</p>
    {/if}
  </section>

  {#if sentences.length > 0}
    <Timeline
      {currentTime}
      {duration}
      {isAudioPlaying}
      {sentences}
      {bookmarks}
      {theme}
      onCycleTheme={cycleTheme}
      onTogglePlayback={togglePlayback}
      onSeek={handleSeek}
      onAddBookmark={addBookmark}
      onRemoveBookmark={removeBookmark}
      onBookmarkFocus={focusBookmark}
    />

    <section class="sentence-list card">
      {#each sentences as sentence, sIdx}
        <article
          class="sentence-row"
          class:flash={flashSentence === sIdx}
          on:mouseleave={() => clearSentenceHover(sIdx)}
          on:animationend={() => (flashSentence = null)}
          bind:this={sentenceRowEls[sIdx]}
        >
          <div class="meta-col">
            <div>#{sIdx + 1}</div>
            {#if isFiniteNumber(sentence.start)}
              {@const start = sentence.start}
              {@const bookmarked = bookmarks.includes(Number(start.toFixed(2)))}
              <button
                type="button"
                class="row-bookmark"
                class:bookmarked={bookmarked}
                title={bookmarked ? 'Remove bookmark for this sentence' : 'Bookmark this sentence'}
                aria-label={bookmarked ? 'Remove bookmark for this sentence' : 'Bookmark this sentence'}
                on:click={() =>
                  bookmarked ? removeBookmark(Number(start.toFixed(2))) : addSentenceBookmark(sentence)}
              >
                <svg
                  viewBox="0 0 24 24"
                  width="14"
                  height="14"
                  fill={bookmarked ? 'currentColor' : 'none'}
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  aria-hidden="true"
                >
                  <path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z" />
                </svg>
              </button>
            {/if}
            <div class="timing">
              {#if isFiniteNumber(sentence.start)}
                {formatTime(sentence.start)}
                {#if isFiniteNumber(sentence.end)}–{formatTime(sentence.end)}{/if}
              {:else}
                --
              {/if}
            </div>
          </div>

          <div class="text-col">
            {#each sentence.displayGroups as group}
              {#if group.kind === 'plain'}
                <!-- svelte-ignore a11y_no_static_element_interactions -->
                <span class="token" on:mouseenter={requestHideWordPopup}>{group.text}</span>
              {:else if group.kind === 'word'}
                {@const gw = sentence.words[group.wordIndex]}
                <!-- svelte-ignore a11y_no_static_element_interactions -->
                <span
                  class={wordClass(sIdx, group.wordIndex, gw, revealState, activeWord)}
                  on:mouseenter={(event) => hoverWord(sIdx, group.wordIndex, event)}
                >{gw.text}</span>
              {:else}
                <span class={phraseClass(sIdx, group.phraseIndex, revealState)} data-phrase={group.phraseIndex}>
                  {#each group.spans as span}
                    {#if span.t === 'text'}
                      <!-- svelte-ignore a11y_no_static_element_interactions -->
                      <span class="token" on:mouseenter={requestHideWordPopup}>{span.text}</span>
                    {:else}
                      {@const pw = sentence.words[span.wordIndex]}
                      <!-- svelte-ignore a11y_no_static_element_interactions -->
                      <span
                        class={baseWordClass(sIdx, span.wordIndex, pw, activeWord)}
                        on:mouseenter={(event) => hoverWord(sIdx, span.wordIndex, event)}
                      >{pw.text}</span>
                    {/if}
                  {/each}
                </span>
              {/if}
            {/each}

            {#if sentenceHasTail(sIdx)}
              <button
                class="tail-btn"
                title="Play unaligned section (read to end)"
                aria-label="Play unaligned section (read to end)"
                on:mouseenter={() => {
                  hideWordPopup();
                  playSentenceTail(sIdx);
                }}
              >
                <svg
                  viewBox="0 0 24 24"
                  width="15"
                  height="15"
                  fill="currentColor"
                  aria-hidden="true"
                >
                  <!-- play arrow reading up to a stop bar => "read to the end" -->
                  <path d="M6 4v16l12-8z" />
                  <rect x="20" y="4" width="2" height="16" rx="1" />
                </svg>
              </button>
            {/if}

            <span class="translation-inline" class:pop-right={translationPopRight}>
              <button
                class="translation-btn"
                aria-label="Show translation"
                on:mouseenter={(event) => {
                  hideWordPopup();
                  // Flip the popup to the right if it would clip off the left edge.
                  const rect = (event.currentTarget as HTMLElement).getBoundingClientRect();
                  const popupWidth = Math.min(460, viewportWidth * 0.58);
                  translationPopRight = rect.left < popupWidth + POPUP_MARGIN;
                  toggleTranslation(sIdx, true);
                }}
                on:mouseleave={() => toggleTranslation(sIdx, false)}
              >
                <svg
                  viewBox="0 0 24 24"
                  width="16"
                  height="16"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  aria-hidden="true"
                >
                  <circle cx="12" cy="12" r="10" />
                  <path d="M2 12h20" />
                  <path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z" />
                </svg>
              </button>
              {#if activeTranslation === sIdx}
                <div class="translation-pop">
                  <div class="translation-pop-head">
                    <svg
                      viewBox="0 0 24 24"
                      width="13"
                      height="13"
                      fill="none"
                      stroke="currentColor"
                      stroke-width="2"
                      stroke-linecap="round"
                      stroke-linejoin="round"
                      aria-hidden="true"
                    >
                      <circle cx="12" cy="12" r="10" />
                      <path d="M2 12h20" />
                      <path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z" />
                    </svg>
                    Translation
                  </div>
                  <div class="translation-pop-body">{sentence.translation || '(no translation)'}</div>
                </div>
              {/if}
            </span>
          </div>
        </article>
      {/each}
    </section>

    <InfoPopup {activeSentence} {activeWord} {revealState} infoPopStyle={infoPopStyle} />
  {/if}

  <audio
    bind:this={audioEl}
    src={audioUrl}
    on:loadedmetadata={onAudioMetadata}
    on:timeupdate={onAudioTimeUpdate}
    on:play={onAudioPlay}
    on:pause={onAudioPause}
    on:ended={onAudioEnded}
  ></audio>
</main>


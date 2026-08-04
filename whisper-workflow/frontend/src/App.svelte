<script>
  import JSZip from 'jszip';
  import { onDestroy, onMount, tick } from 'svelte';

  const AUDIO_EXTS = new Set(['mp3', 'wav', 'm4a', 'ogg', 'webm', 'flac']);

  const HOVER_PLAY_DELAY_MS = 90;
  const STOP_EARLY_EPSILON_SEC = 0.03;
  const POPUP_MARGIN = 12;
  const POPUP_GAP = 10;
  const POPUP_HIDE_DELAY_MS = 180;

  let loading = false;
  let loadError = '';

  let audioUrl = '';
  let audioName = '';
  let jsonName = '';

  let sentences = [];
  let currentTime = 0;
  let duration = 0;
  let audioEl;
  let isAudioPlaying = false;
  let stopAt = null;
  let stopTimer = null;

  let sessionKey = '';
  let bookmarks = [];

  let activeWord = null; // { sentenceIndex, wordIndex, x, y }
  let activeTranslation = null;

  let revealState = {};
  let lastSPressAt = 0;
  let lastSPressKey = '';

  let viewportWidth = 1200;
  let viewportHeight = 800;
  let lastStoredSecond = -1;

  let hoverPlayTimer = null;
  let pendingHover = null;

  let hidePopupTimer = null;
  let scrollRaf = null;
  let scrollRequestToken = 0;

  let infoPopEl;
  let popupHeight = 320;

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

  function formatTime(sec) {
    if (!Number.isFinite(sec)) return '--:--';
    const whole = Math.max(0, Math.floor(sec));
    const min = Math.floor(whole / 60);
    const s = whole % 60;
    return `${String(min).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }

  function normalizeWord(value) {
    return String(value ?? '')
      .normalize('NFKD')
      .replace(/\p{M}/gu, '')
      .toLowerCase()
      .replace(/[^\p{L}\p{N}]+/gu, '');
  }

  function isWordToken(token) {
    return /[\p{L}\p{N}]/u.test(token);
  }

  function tokenizeSentence(text) {
    return String(text ?? '').match(/(\s+|[\p{L}\p{N}'’-]+|[^\s\p{L}\p{N}'’-]+)/gu) ?? [];
  }

  function partLemmaTranslation(part) {
    const ctx = typeof part?.context === 'object' && part.context ? part.context : {};
    return (
      part?.lemTrans ??
      part?.lemmaTranslation ??
      part?.lemma_translation ??
      ctx?.lemmaTranslation ??
      ctx?.lemma_translation ??
      ''
    );
  }

  function expandPartWords(parts) {
    const expanded = [];

    for (const part of parts ?? []) {
      const split = String(part?.phrase ?? '').match(/[\p{L}\p{N}'’-]+/gu) ?? [];
      const phraseWords = split.length ? split : [String(part?.phrase ?? '').trim()].filter(Boolean);
      const timing = Array.isArray(part?.word_timing) ? part.word_timing : [];

      const firstStart = timing.length ? Number(timing[0]?.start) : null;
      const lastEnd = timing.length ? Number(timing[timing.length - 1]?.end) : null;

      for (let i = 0; i < phraseWords.length; i += 1) {
        const word = phraseWords[i];
        const t = timing[i];

        let start = null;
        let end = null;

        if (t && Number.isFinite(Number(t.start)) && Number.isFinite(Number(t.end))) {
          start = Number(t.start);
          end = Number(t.end);
        } else if (Number.isFinite(firstStart) && Number.isFinite(lastEnd)) {
          start = firstStart;
          end = lastEnd;
        }

        expanded.push({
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
    }

    return expanded;
  }

  function matchPartWord(partWords, pointer, targetNorm) {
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

  function buildSentence(rawSentence, sentenceIndex) {
    const tokens = tokenizeSentence(rawSentence?.sentence ?? '');
    const partWords = expandPartWords(rawSentence?.parts ?? []);

    let pointer = 0;
    const words = [];
    const displayTokens = [];

    for (const token of tokens) {
      if (!isWordToken(token)) {
        displayTokens.push({ text: token, isWord: false });
        continue;
      }

      const norm = normalizeWord(token);
      const { match, pointer: nextPointer } = matchPartWord(partWords, pointer, norm);
      pointer = nextPointer;

      const aligned =
        !!match && Number.isFinite(match.start) && Number.isFinite(match.end) && match.end > match.start;

      const wordIndex = words.length;
      words.push({
        text: token,
        aligned,
        start: aligned ? match.start : null,
        end: aligned ? match.end : null,
        translation: match?.translation ?? '',
        role: match?.role ?? '',
        lemma: match?.lemma ?? '',
        lemmaTranslation: match?.lemmaTranslation ?? '',
      });

      displayTokens.push({ text: token, isWord: true, wordIndex });
    }

    const alignedWords = words.filter((w) => w.aligned);
    const start = alignedWords.length ? Math.min(...alignedWords.map((w) => w.start)) : null;
    const end = alignedWords.length ? Math.max(...alignedWords.map((w) => w.end)) : null;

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
      tokens: displayTokens,
      start,
      end,
      trailingStart,
    };
  }

  function parseAnnotation(jsonData) {
    const rawSentences = [];

    const pushOutput = (candidate) => {
      if (!candidate) return;
      if (Array.isArray(candidate?.llm?.output)) {
        for (const s of candidate.llm.output) rawSentences.push(s);
      } else if (Array.isArray(candidate?.output)) {
        for (const s of candidate.output) rawSentences.push(s);
      } else if (candidate?.sentence && Array.isArray(candidate?.parts)) {
        rawSentences.push(candidate);
      }
    };

    if (Array.isArray(jsonData)) {
      for (const entry of jsonData) pushOutput(entry);
    } else {
      pushOutput(jsonData);
      if (Array.isArray(jsonData?.sentences)) {
        for (const s of jsonData.sentences) pushOutput(s);
      }
    }

    return rawSentences.map((s, idx) => buildSentence(s, idx));
  }

  function getStorageKey(name) {
    if (!sessionKey) return '';
    return `language-helper:${name}:${sessionKey}`;
  }

  function loadSessionState() {
    const posKey = getStorageKey('position');
    const bookmarksKey = getStorageKey('bookmarks');

    if (posKey) {
      const raw = localStorage.getItem(posKey);
      const value = Number(raw);
      if (Number.isFinite(value) && value >= 0 && audioEl) {
        audioEl.currentTime = value;
        currentTime = value;
      }
    }

    if (bookmarksKey) {
      const raw = localStorage.getItem(bookmarksKey);
      try {
        const parsed = JSON.parse(raw ?? '[]');
        bookmarks = Array.isArray(parsed)
          ? [...new Set(parsed.map((v) => Number(v)).filter((v) => Number.isFinite(v) && v >= 0))].sort(
              (a, b) => a - b,
            )
          : [];
      } catch {
        bookmarks = [];
      }
    }
  }

  function savePosition() {
    const posKey = getStorageKey('position');
    if (!posKey || !audioEl) return;
    localStorage.setItem(posKey, String(audioEl.currentTime));
  }

  function saveBookmarks() {
    const bookmarksKey = getStorageKey('bookmarks');
    if (!bookmarksKey) return;
    localStorage.setItem(bookmarksKey, JSON.stringify(bookmarks));
  }

  function resetLoadedState() {
    loadError = '';
    sentences = [];
    bookmarks = [];
    revealState = {};
    activeWord = null;
    activeTranslation = null;
    stopAt = null;
    clearStopTimer();
    cancelPendingHoverPlay();
    clearPopupHideTimer();
    clearScrollRaf();
    scrollRequestToken += 1;
    isAudioPlaying = false;
    currentTime = 0;
    duration = 0;
  }

  async function chooseJsonFromZip(files) {
    const jsonCandidates = files.filter((f) => f.name.toLowerCase().endsWith('.json'));
    for (const candidate of jsonCandidates) {
      try {
        const txt = await candidate.async('text');
        const parsed = JSON.parse(txt);
        const sentencesCandidate = parseAnnotation(parsed);
        if (sentencesCandidate.length > 0) {
          return {
            file: candidate,
            parsed,
            sentences: sentencesCandidate,
          };
        }
      } catch {
        // try next candidate
      }
    }
    return null;
  }

  async function loadZipFile(zipFile) {
    loading = true;
    resetLoadedState();

    try {
      const buffer = await zipFile.arrayBuffer();
      const zip = await JSZip.loadAsync(buffer);
      const files = Object.values(zip.files).filter((f) => !f.dir);

      const audioEntry = files.find((f) => {
        const ext = f.name.split('.').pop()?.toLowerCase() ?? '';
        return AUDIO_EXTS.has(ext);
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
      bookmarks = [];
      revealState = {};
    } catch (err) {
      loadError = err instanceof Error ? err.message : 'Failed to load zip file.';
    } finally {
      loading = false;
    }
  }

  async function onZipChange(event) {
    const file = event.currentTarget?.files?.[0];
    if (!file) return;
    await loadZipFile(file);
  }

  function onAudioMetadata() {
    duration = Number.isFinite(audioEl?.duration) ? audioEl.duration : 0;
    lastStoredSecond = -1;
    loadSessionState();
  }

  function onAudioPlay() {
    isAudioPlaying = true;
  }

  function onAudioPause() {
    isAudioPlaying = false;
    stopAt = null;
    clearStopTimer();
  }

  function onAudioEnded() {
    isAudioPlaying = false;
    stopAt = null;
    clearStopTimer();
  }

  function togglePlayback() {
    if (!audioEl) return;

    if (audioEl.paused) {
      stopAt = null;
      clearStopTimer();
      audioEl.play().catch(() => {
        // browser interaction policy might block playback
      });
      return;
    }

    audioEl.pause();
    stopAt = null;
    clearStopTimer();
  }

  function clearStopTimer() {
    if (!stopTimer) return;
    clearTimeout(stopTimer);
    stopTimer = null;
  }

  function scheduleStop(targetSec) {
    clearStopTimer();
    if (!audioEl || !Number.isFinite(targetSec)) return;

    const ms = Math.max(10, (targetSec - audioEl.currentTime) * 1000);
    stopTimer = setTimeout(() => {
      if (!audioEl) return;
      if (audioEl.currentTime >= targetSec - 0.005) {
        audioEl.pause();
        stopAt = null;
        stopTimer = null;
        return;
      }

      // Timer callbacks can fire slightly early, keep watching until actual target.
      scheduleStop(targetSec);
    }, ms);
  }

  function onAudioTimeUpdate() {
    if (!audioEl) return;

    currentTime = audioEl.currentTime;

    if (stopAt !== null && currentTime >= stopAt - 0.005) {
      audioEl.pause();
      stopAt = null;
      clearStopTimer();
    }

    const sec = Math.floor(currentTime);
    if (sec !== lastStoredSecond) {
      lastStoredSecond = sec;
      savePosition();
    }
  }

  function seekTo(value) {
    if (!audioEl || !Number.isFinite(value)) return;
    const clamped = Math.max(0, Math.min(duration || value, value));
    audioEl.currentTime = clamped;
    currentTime = clamped;
    stopAt = null;
    clearStopTimer();
    savePosition();
  }

  function playSegment(start, end) {
    if (!audioEl) return;
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return;

    const now = audioEl.currentTime;
    let playFrom = now;

    if (now > start || start - now > 5) {
      audioEl.currentTime = start;
      playFrom = start;
    }

    const stopTarget = Math.max(playFrom + 0.04, end - STOP_EARLY_EPSILON_SEC);
    stopAt = stopTarget;
    scheduleStop(stopTarget);

    audioEl.play().catch(() => {
      // browser interaction policy might block playback
    });
  }

  function trailingSegmentForSentence(sentenceIndex) {
    const sentence = sentences[sentenceIndex];
    if (!sentence || !Number.isFinite(sentence.trailingStart)) return null;

    let end = duration;
    for (let i = sentenceIndex + 1; i < sentences.length; i += 1) {
      if (Number.isFinite(sentences[i].start)) {
        end = sentences[i].start;
        break;
      }
    }

    if (!Number.isFinite(end) || end <= sentence.trailingStart) {
      end = sentence.trailingStart + 2;
    }

    return { start: sentence.trailingStart, end };
  }

  function playSentenceTail(sentenceIndex) {
    const seg = trailingSegmentForSentence(sentenceIndex);
    if (!seg) return;
    playSegment(seg.start, seg.end);
  }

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

  function clearScrollRaf() {
    if (scrollRaf === null) return;
    cancelAnimationFrame(scrollRaf);
    scrollRaf = null;
  }

  function hideWordPopup() {
    cancelPendingHoverPlay();
    clearPopupHideTimer();
    clearScrollRaf();
    scrollRequestToken += 1;
    activeWord = null;
  }

  function requestHideWordPopup() {
    cancelPendingHoverPlay();
    clearPopupHideTimer();

    hidePopupTimer = setTimeout(() => {
      hidePopupTimer = null;
      clearScrollRaf();
      scrollRequestToken += 1;
      activeWord = null;
    }, POPUP_HIDE_DELAY_MS);
  }

  function scheduleHoverPlay(sentenceIndex, wordIndex) {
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
      playSegment(word.start, word.end);
      hoverPlayTimer = null;
    }, HOVER_PLAY_DELAY_MS);
  }

  async function centerActiveWordInInfoTable() {
    if (!activeWord) return;

    const token = ++scrollRequestToken;
    await tick();
    if (!activeWord || !infoPopEl || token !== scrollRequestToken) return;

    popupHeight = infoPopEl.offsetHeight || popupHeight;

    // Rows after the active word are truncated; scrolling to end pins current row to the anchor.
    infoPopEl.scrollTop = infoPopEl.scrollHeight;

    clearScrollRaf();
    scrollRaf = requestAnimationFrame(() => {
      if (!activeWord || !infoPopEl || token !== scrollRequestToken) return;
      infoPopEl.scrollTop = infoPopEl.scrollHeight;
      scrollRaf = null;
    });
  }

  function hoverWord(sentenceIndex, wordIndex, event) {
    if (event?.buttons === 1) return;
    if (window.getSelection()?.type === 'Range') return;

    const sentence = sentences[sentenceIndex];
    const word = sentence?.words?.[wordIndex];
    if (!word) {
      requestHideWordPopup();
      return;
    }

    clearPopupHideTimer();

    const rect = event.currentTarget.getBoundingClientRect();
    const x = rect.left + rect.width / 2;
    const y = rect.top;

    activeWord = {
      sentenceIndex,
      wordIndex,
      x,
      y,
    };

    centerActiveWordInInfoTable();

    if (word.aligned) {
      scheduleHoverPlay(sentenceIndex, wordIndex);
    } else {
      cancelPendingHoverPlay();
    }
  }

  function clearSentenceHover(sentenceIndex) {
    cancelPendingHoverPlay();
    requestHideWordPopup();
    if (activeTranslation === sentenceIndex) {
      activeTranslation = null;
    }
  }

  function wordRevealKey(sentenceIndex, wordIndex) {
    return `${sentenceIndex}:${wordIndex}`;
  }

  function revealLevel(sentenceIndex, wordIndex, _tick) {
    return revealState[wordRevealKey(sentenceIndex, wordIndex)] ?? 0;
  }

  function setRevealLevel(sentenceIndex, wordIndex, level) {
    const key = wordRevealKey(sentenceIndex, wordIndex);
    const current = revealState[key] ?? 0;
    revealState = {
      ...revealState,
      [key]: Math.max(current, level),
    };
  }

  function repeatCurrentWord() {
    if (!activeWord || !activeSentence) return;
    const word = activeSentence.words[activeWord.wordIndex];
    if (!word?.aligned) return;
    playSegment(word.start, word.end);
  }

  function onKeyDown(event) {
    const key = event.key.toLowerCase();
    if (key !== 's' && key !== 'd') return;
    if (!activeWord || !activeSentence) return;

    if (key === 'd') {
      event.preventDefault();
      repeatCurrentWord();
      return;
    }

    event.preventDefault();

    const sentenceIndex = activeWord.sentenceIndex;
    const wordIndex = activeWord.wordIndex;
    const word = activeSentence.words[wordIndex];

    if (!word) return;

    const revealKey = wordRevealKey(sentenceIndex, wordIndex);
    const now = Date.now();
    const isDouble = lastSPressKey === revealKey && now - lastSPressAt < 450;

    const missingLemmaInfo = !word.lemma || !word.lemmaTranslation;

    if (isDouble || missingLemmaInfo) {
      setRevealLevel(sentenceIndex, wordIndex, 2);
    } else {
      setRevealLevel(sentenceIndex, wordIndex, 1);
    }

    lastSPressAt = now;
    lastSPressKey = revealKey;
    centerActiveWordInInfoTable();
  }

  function wordClass(sentenceIndex, wordIndex, word, _tick) {
    const level = revealLevel(sentenceIndex, wordIndex, _tick);
    const isActive =
      activeWord?.sentenceIndex === sentenceIndex && activeWord?.wordIndex === wordIndex;

    return [
      'word',
      word.aligned ? 'aligned' : 'unaligned',
      isActive ? 'active' : '',
      level === 1 ? 'revealed-orange' : '',
      level >= 2 ? 'revealed-red' : '',
    ]
      .filter(Boolean)
      .join(' ');
  }

  function addBookmark() {
    if (!audioEl) return;
    const t = Number(audioEl.currentTime.toFixed(2));
    bookmarks = [...new Set([...bookmarks, t])].sort((a, b) => a - b);
    saveBookmarks();
  }

  function removeBookmark(t) {
    bookmarks = bookmarks.filter((b) => b !== t);
    saveBookmarks();
  }

  function jumpToSentence(sentence) {
    if (!Number.isFinite(sentence?.start)) return;
    seekTo(sentence.start);
  }

  function toggleTranslation(sentenceIndex, show) {
    activeTranslation = show ? sentenceIndex : null;
  }

  onMount(() => {
    viewportWidth = window.innerWidth;
    viewportHeight = window.innerHeight;

    const onResize = () => {
      viewportWidth = window.innerWidth;
      viewportHeight = window.innerHeight;
      if (infoPopEl) {
        popupHeight = infoPopEl.offsetHeight || popupHeight;
      }
      if (activeWord) {
        centerActiveWordInInfoTable();
      }
    };

    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('resize', onResize);

    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('resize', onResize);
    };
  });

  onDestroy(() => {
    cancelPendingHoverPlay();
    clearPopupHideTimer();
    clearScrollRaf();
    clearStopTimer();
    if (audioUrl) URL.revokeObjectURL(audioUrl);
  });
</script>

<main class="app">
  <section class="loader card">
    <h1>Language Learning Helper</h1>
    <p>Open one zip file containing an audio file and the annotation JSON.</p>
    <input type="file" accept=".zip" on:change={onZipChange} />
    {#if loading}
      <p class="hint">Loading zip…</p>
    {/if}
    {#if loadError}
      <p class="error">{loadError}</p>
    {/if}
    {#if audioName && jsonName}
      <p class="hint">Loaded: <b>{audioName}</b> + <b>{jsonName}</b></p>
    {/if}
  </section>

  {#if sentences.length > 0}
    <section class="timeline card">
      <div class="timeline-head">
        <span class="timeline-time">{formatTime(currentTime)} / {formatTime(duration)}</span>
        <div class="timeline-actions">
          <button type="button" class="playback-btn" class:playing={isAudioPlaying} on:click={togglePlayback}>
            <span class="playback-icon">⏯</span>
            <span class="playback-label">Play/Pause</span>
          </button>
          <button type="button" class="bookmark-add" on:click={addBookmark}>+ bookmark</button>
        </div>
      </div>

      <input
        class="seek"
        type="range"
        min="0"
        max={duration || 0}
        step="0.01"
        value={currentTime}
        on:input={(event) => seekTo(Number(event.currentTarget.value))}
      />

      <div class="marker-lane">
        {#each sentences as sentence}
          {#if Number.isFinite(sentence.start) && duration > 0}
            <button
              class="marker sentence-marker"
              style={`left:${(sentence.start / duration) * 100}%`}
              title={`Sentence ${sentence.index + 1} (${formatTime(sentence.start)})`}
              on:click={() => jumpToSentence(sentence)}
            ></button>
          {/if}
        {/each}

        {#each bookmarks as bookmark}
          {#if duration > 0}
            <button
              class="marker bookmark-marker"
              style={`left:${(bookmark / duration) * 100}%`}
              title={`Bookmark ${formatTime(bookmark)}`}
              on:click={() => seekTo(bookmark)}
            ></button>
          {/if}
        {/each}
      </div>

      {#if bookmarks.length > 0}
        <div class="bookmark-list">
          {#each bookmarks as bookmark}
            <span class="bookmark-chip">
              <button on:click={() => seekTo(bookmark)}>{formatTime(bookmark)}</button>
              <button class="remove" on:click={() => removeBookmark(bookmark)}>×</button>
            </span>
          {/each}
        </div>
      {/if}
    </section>

    <section class="sentence-list card">
      {#each sentences as sentence, sIdx}
        <article class="sentence-row" on:mouseleave={() => clearSentenceHover(sIdx)}>
          <div class="meta-col">
            <div>#{sIdx + 1}</div>
            <div class="timing">
              {#if Number.isFinite(sentence.start)}
                {formatTime(sentence.start)}
                {#if Number.isFinite(sentence.end)}–{formatTime(sentence.end)}{/if}
              {:else}
                --
              {/if}
            </div>
          </div>

          <div class="text-col">
            {#each sentence.tokens as token}
              {#if token.isWord}
                <!-- svelte-ignore a11y_no_static_element_interactions -->
                <span
                  class={wordClass(sIdx, token.wordIndex, sentence.words[token.wordIndex], revealState)}
                  on:mouseenter={(event) => hoverWord(sIdx, token.wordIndex, event)}
                >{token.text}</span>
              {:else}
                <!-- svelte-ignore a11y_no_static_element_interactions -->
                <span class="token" on:mouseenter={requestHideWordPopup}>{token.text}</span>
              {/if}
            {/each}

            {#if Number.isFinite(sentence.trailingStart)}
              <button
                class="tail-btn"
                title="Play trailing unaligned section"
                on:mouseenter={() => {
                  hideWordPopup();
                  playSentenceTail(sIdx);
                }}
              >
                ⟫
              </button>
            {/if}

            <span class="translation-inline">
              <button
                class="translation-btn"
                on:mouseenter={() => {
                  hideWordPopup();
                  toggleTranslation(sIdx, true);
                }}
                on:mouseleave={() => toggleTranslation(sIdx, false)}
              >
                🌐
              </button>
              {#if activeTranslation === sIdx}
                <div class="translation-pop">
                  <div class="translation-pop-label">Translation</div>
                  <div class="translation-pop-text">{sentence.translation || '(no translation)'}</div>
                </div>
              {/if}
            </span>
          </div>
        </article>
      {/each}
    </section>

    {#if activeWord && activeSentence}
      <aside class="info-pop" bind:this={infoPopEl} style={infoPopStyle}>
        <div class="info-title">Press <b>S</b> to reveal lemma info (double-press for full row). Press <b>D</b> to repeat current word.</div>
        <table>
          <thead>
            <tr>
              <th>word</th>
              <th>lemma</th>
              <th>lemmaTranslation</th>
              <th>role</th>
              <th>translation</th>
            </tr>
          </thead>
          <tbody>
            {#each activeSentence.words.slice(0, activeWord.wordIndex + 1) as row, rowIdx}
              {@const level = revealLevel(activeWord.sentenceIndex, rowIdx, revealState)}
              <tr class:current={rowIdx === activeWord.wordIndex} data-row={rowIdx}>
                <td>{row.text}</td>
                <td>{level >= 1 ? row.lemma || '—' : '•'}</td>
                <td>{level >= 1 ? row.lemmaTranslation || '—' : '•'}</td>
                <td>{level >= 2 ? row.role || '—' : '•'}</td>
                <td>{level >= 2 ? row.translation || '—' : '•'}</td>
              </tr>
            {/each}
          </tbody>
        </table>
      </aside>
    {/if}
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

<style>
  :global(body) {
    margin: 0;
    font-family: Inter, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    background: #f6f6f8;
    color: #1a1a1a;
  }

  .app {
    padding: 14px;
    display: grid;
    gap: 12px;
  }

  .card {
    background: #fff;
    border: 1px solid #e5e7eb;
    border-radius: 12px;
    padding: 12px;
  }

  .loader h1 {
    margin: 0 0 8px;
    font-size: 1.25rem;
  }

  .loader p {
    margin: 0 0 10px;
  }

  .hint {
    color: #6b7280;
    font-size: 0.9rem;
  }

  .error {
    color: #b91c1c;
    font-size: 0.9rem;
  }

  .timeline {
    position: sticky;
    top: 0;
    z-index: 4;
  }

  .timeline-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 6px;
    color: #4b5563;
    font-size: 0.9rem;
  }

  .seek {
    width: 100%;
    margin: 0;
  }

  .marker-lane {
    position: relative;
    height: 12px;
    margin-top: 4px;
    border-radius: 999px;
    background: #f3f4f6;
    overflow: hidden;
  }

  .marker {
    position: absolute;
    top: 0;
    width: 6px;
    height: 100%;
    border: 0;
    transform: translateX(-50%);
    cursor: pointer;
  }

  .sentence-marker {
    background: #9ca3af;
  }

  .bookmark-marker {
    background: #f59e0b;
  }

  .timeline-time {
    font-variant-numeric: tabular-nums;
  }

  .timeline-actions {
    display: flex;
    align-items: center;
    gap: 6px;
  }

  .playback-btn,
  .bookmark-add {
    border: 1px solid #d1d5db;
    background: #fff;
    border-radius: 8px;
    padding: 2px 8px;
    cursor: pointer;
  }

  .playback-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    width: 124px;
  }

  .playback-btn.playing {
    background: #eff6ff;
    border-color: #93c5fd;
  }

  .playback-icon {
    width: 1.2em;
    text-align: center;
    display: inline-block;
  }

  .playback-label {
    text-align: left;
  }

  .bookmark-list {
    display: flex;
    gap: 6px;
    margin-top: 8px;
    flex-wrap: wrap;
  }

  .bookmark-chip {
    display: inline-flex;
    border: 1px solid #d1d5db;
    border-radius: 999px;
    overflow: hidden;
    background: #fff;
  }

  .bookmark-chip button {
    border: 0;
    background: transparent;
    padding: 3px 8px;
    cursor: pointer;
  }

  .bookmark-chip .remove {
    color: #b91c1c;
    border-left: 1px solid #e5e7eb;
  }

  .sentence-list {
    min-height: 60vh;
  }

  .sentence-row {
    display: grid;
    grid-template-columns: 88px 1fr;
    gap: 10px;
    align-items: start;
    padding: 10px 0;
    border-bottom: 1px solid #f1f5f9;
  }

  .sentence-row:last-child {
    border-bottom: 0;
  }

  .meta-col {
    font-size: 0.75rem;
    color: #9ca3af;
    line-height: 1.45;
  }

  .timing {
    margin-top: 4px;
  }

  .text-col {
    font-size: 2rem;
    line-height: 1.9;
    word-break: break-word;
  }

  .token {
    color: inherit;
    user-select: text;
  }

  .word {
    border-radius: 6px;
    transition: background-color 120ms ease;
    font: inherit;
    border: 0;
    background: transparent;
    color: inherit;
    padding: 0;
    user-select: text;
  }

  .word.aligned {
    cursor: pointer;
  }

  .word.unaligned {
    color: #9ca3af;
    cursor: default;
  }

  .word.active {
    background: #dbeafe;
  }

  .word.revealed-orange {
    background: rgba(251, 146, 60, 0.18);
  }

  .word.revealed-red {
    background: rgba(239, 68, 68, 0.18);
  }

  .tail-btn {
    margin-left: 8px;
    border: 1px solid #d1d5db;
    background: #fff;
    color: #6b7280;
    border-radius: 7px;
    cursor: pointer;
    font-size: 0.75rem;
    vertical-align: middle;
  }

  .translation-inline {
    position: relative;
    display: inline-flex;
    align-items: center;
    margin-left: 8px;
    vertical-align: middle;
  }

  .translation-btn {
    border: 1px solid #d1d5db;
    color: #6b7280;
    background: #fff;
    border-radius: 999px;
    width: 28px;
    height: 28px;
    cursor: pointer;
    font-size: 0.8rem;
  }

  .translation-pop {
    position: absolute;
    right: calc(100% + 10px);
    top: 50%;
    transform: translateY(-50%);
    width: min(460px, 58vw);
    background: #0f172a;
    color: #f8fafc;
    border: 1px solid rgba(148, 163, 184, 0.45);
    border-radius: 12px;
    padding: 12px 14px;
    box-shadow: 0 10px 25px rgba(0, 0, 0, 0.25);
    line-height: 1.45;
    z-index: 6;
  }

  .translation-pop-label {
    font-size: 0.72rem;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: #93c5fd;
    margin-bottom: 6px;
  }

  .translation-pop-text {
    font-size: 1.08rem;
    line-height: 1.55;
    font-weight: 500;
  }

  .info-pop {
    position: fixed;
    width: min(820px, 92vw);
    max-height: min(360px, 58vh);
    overflow: auto;
    border: 1px solid #d1d5db;
    border-radius: 10px;
    background: #ffffff;
    box-shadow: 0 10px 30px rgba(0, 0, 0, 0.18);
    z-index: 10;
    padding: 8px;
  }

  .info-title {
    font-size: 0.75rem;
    color: #4b5563;
    margin-bottom: 6px;
  }

  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.8rem;
  }

  th,
  td {
    border-bottom: 1px solid #f1f5f9;
    padding: 4px 6px;
    text-align: left;
    vertical-align: top;
  }

  th {
    color: #6b7280;
    font-weight: 600;
    background: #f8fafc;
    position: sticky;
    top: 0;
  }

  tr.current td {
    background: #eff6ff;
  }

  @media (max-width: 900px) {
    .sentence-row {
      grid-template-columns: 60px 1fr;
    }

    .text-col {
      font-size: 1.45rem;
      line-height: 1.75;
    }

    .translation-pop {
      width: min(320px, 80vw);
    }

    .translation-pop-text {
      font-size: 0.98rem;
    }
  }
</style>

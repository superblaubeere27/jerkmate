<!--
  Timeline — the sticky playback bar above the sentence list.
  Purely presentational: it renders the play button, a single merged seek
  track (progress fill + mapped sentence chunks + bookmark markers + playhead)
  and the bookmark chips, reporting interactions through callback props.

  Clicking or dragging anywhere on the merged track seeks to that time (the
  parent handles scrolling + highlighting the corresponding sentence).
-->
<script lang="ts">
  import { formatTime, isFiniteNumber } from '../lib/utils';
  import type { Sentence } from '../lib/types';

  export let currentTime: number;
  export let duration: number;
  export let isAudioPlaying: boolean;
  export let sentences: Sentence[];
  export let bookmarks: number[];
  export let theme: 'light' | 'dark' | 'system';

  export let onCycleTheme: () => void;
  export let onTogglePlayback: () => void;
  export let onSeek: (value: number) => void;
  export let onAddBookmark: () => void;
  export let onRemoveBookmark: (value: number) => void;
  export let onBookmarkFocus: (value: number) => void;

  let trackEl: HTMLDivElement | null = null;
  let dragging = false;

  const pct = (value: number) => (duration > 0 ? (value / duration) * 100 : 0);

  /** Convert a pointer position on the track into a seek time and report it. */
  function seekFromEvent(event: PointerEvent | MouseEvent) {
    if (!trackEl) return;
    const rect = trackEl.getBoundingClientRect();
    const ratio = (event.clientX - rect.left) / rect.width;
    const clamped = Math.max(0, Math.min(1, ratio));
    onSeek(Number((clamped * duration).toFixed(2)));
  }

  function onPointerDown(event: PointerEvent) {
    dragging = true;
    trackEl?.setPointerCapture(event.pointerId);
    seekFromEvent(event);
  }

  function onPointerMove(event: PointerEvent) {
    if (!dragging) return;
    seekFromEvent(event);
  }

  function onPointerUp(event: PointerEvent) {
    dragging = false;
    if (trackEl?.hasPointerCapture(event.pointerId)) {
      trackEl.releasePointerCapture(event.pointerId);
    }
  }

  /** Arrow keys step the playhead, matching the old range input behaviour. */
  function onKeyDown(event: KeyboardEvent) {
    const step = event.shiftKey ? 10 : 1;
    let next = currentTime;
    if (event.key === 'ArrowRight' || event.key === 'ArrowUp') {
      next = Math.min(duration, currentTime + step);
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowDown') {
      next = Math.max(0, currentTime - step);
    } else {
      return;
    }
    event.preventDefault();
    onSeek(Number(next.toFixed(2)));
  }
</script>

<section class="timeline card">
  <div class="timeline-head">
    <span class="timeline-time">{formatTime(currentTime)} / {formatTime(duration)}</span>
    <div class="timeline-actions">
      <button
        type="button"
        class="theme-toggle"
        title="Theme: {theme} (click to change)"
        aria-label="Toggle color theme"
        on:click={onCycleTheme}
      >
        {#if theme === 'dark'}
          <!-- Moon -->
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" />
          </svg>
        {:else if theme === 'light'}
          <!-- Sun -->
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <circle cx="12" cy="12" r="5" />
            <line x1="12" y1="1" x2="12" y2="3" />
            <line x1="12" y1="21" x2="12" y2="23" />
            <line x1="4.22" y1="4.22" x2="5.64" y2="5.64" />
            <line x1="18.36" y1="18.36" x2="19.78" y2="19.78" />
            <line x1="1" y1="12" x2="3" y2="12" />
            <line x1="21" y1="12" x2="23" y2="12" />
            <line x1="4.22" y1="19.78" x2="5.64" y2="18.36" />
            <line x1="18.36" y1="5.64" x2="19.78" y2="4.22" />
          </svg>
        {:else}
          <!-- System / auto -->
          <svg
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <rect x="2" y="3" width="20" height="14" rx="2" ry="2" />
            <line x1="8" y1="21" x2="16" y2="21" />
            <line x1="12" y1="17" x2="12" y2="21" />
          </svg>
        {/if}
      </button>

      <button type="button" class="playback-btn" class:playing={isAudioPlaying} on:click={onTogglePlayback}>
        <span class="playback-icon">⏯</span>
        <span class="playback-label">Play/Pause</span>
      </button>
      <button type="button" class="bookmark-add" on:click={onAddBookmark}>+ bookmark</button>
    </div>
  </div>

  <div
    class="timeline-track"
    class:grabbing={dragging}
    bind:this={trackEl}
    role="slider"
    aria-label="Seek"
    aria-valuemin="0"
    aria-valuemax={duration || 0}
    aria-valuenow={currentTime}
    tabindex="0"
    title="Click or drag to seek"
    on:pointerdown={onPointerDown}
    on:pointermove={onPointerMove}
    on:pointerup={onPointerUp}
    on:pointercancel={onPointerUp}
    on:keydown={onKeyDown}
  >
    <!-- Playback progress fill -->
    <div class="track-progress" style={`width:${pct(currentTime)}%`}></div>

    <!-- Mapped sentence chunks (each sentence's aligned span) -->
    {#each sentences as sentence}
      {#if duration > 0}
        {@const start = sentence.start}
        {@const end = sentence.end}
        {#if isFiniteNumber(start) && isFiniteNumber(end) && end > start}
          <div
            class="track-chunk"
            style={`left:${pct(start)}%; width:${pct(end - start)}%;`}
            title={`Sentence ${sentence.index + 1} (${formatTime(start)} – ${formatTime(end)})`}
          ></div>
        {:else if isFiniteNumber(start)}
          <div
            class="track-chunk track-chunk-point"
            style={`left:${pct(start)}%;`}
            title={`Sentence ${sentence.index + 1} (${formatTime(start)})`}
          ></div>
        {/if}
      {/if}
    {/each}

    <!-- Bookmark markers (generous hit area; hover reveals a time label) -->
    {#each bookmarks as bookmark}
      {#if duration > 0}
        <button
          type="button"
          class="track-bookmark"
          style={`left:${pct(bookmark)}%`}
          aria-label={`Go to bookmark ${formatTime(bookmark)}`}
          on:click={() => onBookmarkFocus(bookmark)}
          on:pointerdown={(event) => event.stopPropagation()}
        >
          <span class="track-bookmark-bar"></span>
          <span class="track-bookmark-label">{formatTime(bookmark)}</span>
        </button>
      {/if}
    {/each}

    <!-- Playhead indicator -->
    <div class="track-playhead" style={`left:${pct(currentTime)}%`}></div>
  </div>

  {#if bookmarks.length > 0}
    <div class="bookmark-list">
      {#each bookmarks as bookmark}
        <span class="bookmark-chip">
          <button on:click={() => onBookmarkFocus(bookmark)}>{formatTime(bookmark)}</button>
          <button class="remove" on:click={() => onRemoveBookmark(bookmark)}>×</button>
        </span>
      {/each}
    </div>
  {/if}
</section>

<!--
  Timeline — the sticky playback bar above the sentence list.
  Purely presentational: it renders the play button, seek bar, sentence markers
  and bookmarks, and reports interactions through callback props.
-->
<script lang="ts">
  import { formatTime, isFiniteNumber } from '../lib/utils';
  import type { Sentence } from '../lib/types';

  export let currentTime: number;
  export let duration: number;
  export let isAudioPlaying: boolean;
  export let sentences: Sentence[];
  export let bookmarks: number[];

  export let onTogglePlayback: () => void;
  export let onSeek: (value: number) => void;
  export let onAddBookmark: () => void;
  export let onRemoveBookmark: (value: number) => void;
  export let onJumpToSentence: (sentence: Sentence) => void;
  export let onBookmarkFocus: (value: number) => void;
</script>

<section class="timeline card">
  <div class="timeline-head">
    <span class="timeline-time">{formatTime(currentTime)} / {formatTime(duration)}</span>
    <div class="timeline-actions">
      <button type="button" class="playback-btn" class:playing={isAudioPlaying} on:click={onTogglePlayback}>
        <span class="playback-icon">⏯</span>
        <span class="playback-label">Play/Pause</span>
      </button>
      <button type="button" class="bookmark-add" on:click={onAddBookmark}>+ bookmark</button>
    </div>
  </div>

  <input
    class="seek"
    type="range"
    min="0"
    max={duration || 0}
    step="0.01"
    value={currentTime}
    on:input={(event) => onSeek(Number(event.currentTarget.value))}
  />

  <div class="marker-lane">
    {#each sentences as sentence}
      {#if duration > 0}
        {@const start = sentence.start}
        {#if isFiniteNumber(start)}
          <button
            class="marker sentence-marker"
            style={`left:${(start / duration) * 100}%`}
            title={`Sentence ${sentence.index + 1} (${formatTime(start)})`}
            on:click={() => onJumpToSentence(sentence)}
          ></button>
        {/if}
      {/if}
    {/each}

    {#each bookmarks as bookmark}
      {#if duration > 0}
        <button
          class="marker bookmark-marker"
          style={`left:${(bookmark / duration) * 100}%`}
          title={`Bookmark ${formatTime(bookmark)}`}
          on:click={() => onBookmarkFocus(bookmark)}
        ></button>
      {/if}
    {/each}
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

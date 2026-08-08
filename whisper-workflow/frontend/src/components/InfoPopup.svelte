<!--
  InfoPopup — the floating table that shows phrase / lemma / role / translation
  for the currently hovered word.

  It owns its own DOM element and scroll management: whenever the active word
  or the reveal state changes, the active row is pinned to the bottom so the
  user sees the info for the word they are looking at. It also re-pins on
  window resize.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import type { ActiveWord, Sentence } from '../lib/types';

  export let activeSentence: Sentence | null;
  export let activeWord: ActiveWord | null;
  export let revealState: Record<string, number>;
  export let infoPopStyle: string;

  let infoBodyEl: HTMLElement | null = null;
  let scrollRaf: number | null = null;

  function phraseRevealKey(sentenceIndex: number, phraseIndex: number): string {
    return `${sentenceIndex}:${phraseIndex}`;
  }

  // `state` is passed in from the template so Svelte tracks `revealState` as a
  // dependency of the `{@const level = ...}` expression and updates the table
  // when the reveal level changes (reads inside helpers are not tracked).
  function revealLevel(
    sentenceIndex: number,
    phraseIndex: number,
    state: Record<string, number>,
  ): number {
    return state[phraseRevealKey(sentenceIndex, phraseIndex)] ?? 0;
  }

  /** Pin the active row to the bottom of the table. Idempotent, so races are harmless. */
  function centerActiveWord(): void {
    if (!activeWord || !infoBodyEl) return;
    infoBodyEl.scrollTop = infoBodyEl.scrollHeight;
    if (scrollRaf !== null) cancelAnimationFrame(scrollRaf);
    scrollRaf = requestAnimationFrame(() => {
      if (infoBodyEl) infoBodyEl.scrollTop = infoBodyEl.scrollHeight;
      scrollRaf = null;
    });
  }

  // Re-pin whenever the hovered word or the reveal state changes.
  $: {
    void revealState;
    if (activeWord) centerActiveWord();
  }

  function onResize(): void {
    if (activeWord) centerActiveWord();
  }

  onMount(() => {
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  });
</script>

{#if activeWord && activeSentence}
  {@const activePhraseIndex = activeSentence.words[activeWord.wordIndex].phraseIndex}
  <aside class="info-pop" style={infoPopStyle}>
    <div class="info-title">Press <b>S</b> to reveal lemma info (double-press for full row). Press <b>D</b> to repeat current word.</div>
    <div class="info-body" bind:this={infoBodyEl}>
    <table>
      <thead>
        <tr>
          <th>Phrase</th>
          <th>Lemma</th>
          <th>Lemma translation</th>
          <th>Role</th>
          <th>Translation</th>
        </tr>
      </thead>
      <tbody>
        {#each activeSentence.phrases.filter((p) => p.phraseIndex <= activePhraseIndex) as phrase, rowIdx}
          {@const level = revealLevel(activeWord.sentenceIndex, phrase.phraseIndex, revealState)}
          <tr class:current={phrase.phraseIndex === activePhraseIndex} data-row={rowIdx}>
            <td>{phrase.text}</td>
            <td>{level >= 1 ? phrase.lemma || '—' : '•'}</td>
            <td>{level >= 1 ? phrase.lemmaTranslation || '—' : '•'}</td>
            <td>{level >= 2 ? phrase.role || '—' : '•'}</td>
            <td>{level >= 2 ? phrase.translation || '—' : '•'}</td>
          </tr>
        {/each}
      </tbody>
    </table>
    </div>
  </aside>
{/if}

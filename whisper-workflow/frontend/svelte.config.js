import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';

/**
 * Svelte configuration. `vitePreprocess` is what lets Vite (and `svelte-check`)
 * process TypeScript inside `<script lang="ts">` blocks and in `src/lib/*.ts`.
 */
export default {
  preprocess: vitePreprocess(),
};
